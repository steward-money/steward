"""Ask, from a button: the gateway of the install's own release resolved on ghcr.io, pulled by that digest, checked
with cosign against that release (an image that fails is removed, and nothing from it runs), pinned in the project
and started by compose's gateway profile, with Steward told where it is (one restart). Everything after that is read
from the gateway itself: its name check still starting, then whether it has a Claude key and whether Steward is
paired.

Turning it off stops the gateway (and Ollama on its card, and a model download this window started) and takes the
gateway's address out of Steward's settings (one restart). Its containers and its four volumes stay, with the key, the
pairing and the models in them, and the record keeps the gateway's pin, so turning it on again needs no key and no
code, and downloads nothing unless an update taken while it was off dropped the pin, or Docker removed the pinned
image (then it is pulled again by its digest and checked): that is the Undo. A download it stopped shows as stopped
then, and resumes when asked.

The install record is written before `compose up`, so a window closed at any step resumes from what the record and
Docker say. A run that fails after it turned Ask on in the record puts the record and the project back to off. Ask
is only for an install this window made: an adopted one keeps the gateway its own files set. Nothing here logs, and
the gateway's answers are read in their expected shape or not at all.

The Claude key comes in one request body and goes out on the standard input of the gateway's `set-key`, in the
gateway's container only: never in an argument, an environment, the manager's volume, a log, an exception or an
answer. Only the bare shape is passed on, as it was typed; nothing is trimmed here. Then the gateway checks it with
Anthropic: a key Anthropic refuses is removed again, and one it didn't answer for is kept and said to be unchecked.

The pairing code comes from the gateway's `pair --json`, in exactly its own shape, and is held in this process's memory
only, with its ten minutes on the manager's own clock. It is shown in `GET /api/ask` alone, for a person to read and
type into Steward: nothing here hands it to Steward, writes it or puts it in a link. It goes when the gateway says it
is paired or that no pairing waits (ten minutes, or five wrong tries in Steward), when its ten minutes are up, and when
Ask is turned off."""
import contextlib
import json
import math
import re
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from steward_manager import gateway_exec, signed
from steward_manager.compose import ComposeError
from steward_manager.engine import EngineError, ExecCmd, no_space
from steward_manager.facts import GIB
from steward_manager.hostpath import BadFolder, for_words, host_kind
from steward_manager.paces import NAMES_MEMORY_GB
from steward_manager.project import GATEWAY, OTHER_IMAGES, AskSetting, Install, read_install
from steward_manager.registry import RegistryError
from steward_manager.release import version
from steward_manager.runs import Claim, NoRecord, change_install
from steward_manager.start import HEALTH_EVERY_S, HEALTH_WAIT_S
from steward_manager.steward_exec import BadAnswer, find_service, find_steward, healthy

if TYPE_CHECKING:
    from steward_manager.server import Deps

GATEWAY_IMAGE = OTHER_IMAGES[GATEWAY]
Phase = Literal["off", "downloading", "checking", "starting", "name_check", "key", "pair", "on", "turning_off"]
AskError = Literal["not_own", "needs_memory", "offline", "disk_full", "not_signed", "unchecked", "compose", "no_answer",
                   "busy"]
KEY_SHAPE = re.compile(r"[A-Za-z0-9_-]{20,512}", re.ASCII)
MAX_KEY_BODY = 2048
KeyOutcome = Literal["saved", "unchecked", "billing", "config", "refused", "refused_kept", "unsure", "failed"]
Checked = Literal["ok", "refused", "no_key", "cap_spent", "billing", "config"]
# What the manager holds against the key the gateway has: it wasn't checked with Anthropic (no answer, this month's cap
# spent, or the gateway's settings couldn't be read), or Anthropic refused it and it is still there (the gateway
# couldn't remove it, or it was found so after a restart): both hold Ask at the key step.
KeyNote = Literal["unchecked", "cap_spent", "billing", "config", "refused_kept", "refused_held"]
HOLDS_AT_KEY: frozenset[str] = frozenset({"refused_kept", "refused_held"})
TAKES_A_KEY: frozenset[Phase] = frozenset({"key", "pair", "on"})
CODE_RE = re.compile(r"[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{3}-[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{3}")
CODE_S = 600
CODE_MINUTES = CODE_S // 60


class NotReady(Exception):
    """The gateway isn't at a step that takes this yet: Ask is off, or still turning on or off."""


def _each_once(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object whose keys are each given once, as server._once reads the reset's body (ask.py can't import the
    server, which imports it)."""
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key given twice")
    return dict(pairs)


def key_from_body(raw: bytes) -> str | None:
    """The key from the window's body: a JSON object with exactly `key`, given once, a string in KEY_SHAPE as it is.
    Anything else is None, and nothing of it is kept or shown."""
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_each_once)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict) or set(body) != {"key"}:
        return None
    key = body["key"]
    return key if isinstance(key, str) and KEY_SHAPE.fullmatch(key) else None


def _check(code: int, answer: object) -> Checked | None:
    """What the gateway's check said, when it is {"ok": true} (exit 0) or {"ok": false, "why": "refused" | "no_key" |
    "cap_spent" | "billing" | "config"} (exit 1); None for anything else, Anthropic not answering included."""
    if code == 0 and answer == {"ok": True}:
        return "ok"
    if code == 1 and isinstance(answer, dict) and set(answer) == {"ok", "why"} and answer["ok"] is False \
            and answer["why"] in ("refused", "no_key", "cap_spent", "billing", "config"):
        return answer["why"]
    return None


WRITE_ERRORS = (OSError, ValueError, BadFolder, EngineError)


def write_ask(deps: "Deps", claim: Claim, change, *, pin: str | None = None) -> Install:
    """Under `claim`: the record as it is now with its Ask setting changed by `change` (and the gateway pinned at
    `pin`), then the project from it; compose.yml and serve.json stay as the install's release wrote them.
    runs.NoRecord with no record; any of WRITE_ERRORS when either can't be written."""
    def changed(install: Install) -> Install:
        others = {**install.others, GATEWAY: pin} if pin is not None else install.others
        return replace(install, ask=change(install.ask), others=others)
    return change_install(deps, claim, changed)


class _Failed(Exception):
    def __init__(self, error: AskError) -> None:
        super().__init__(error)
        self.error = error


class _Stopped(Exception):
    """Turning Ask off ends a run that is still turning it on."""


def _view(phase: Phase = "off", **kw) -> dict:
    return {"phase": phase, "error": None, "download": [0, 0], "kept": False, "key": False, "paired": False,
            "code": None, "code_seconds": None, "key_note": None} | kw


def _iso(deps: "Deps") -> str:
    return deps.now().isoformat().replace("+00:00", "Z")


def _on(ask: AskSetting | None) -> bool:
    return ask is not None and ask.on


def _kept(install: Install | None) -> bool:
    """Ask was turned on here once and is off now: its key, pairing and models are kept."""
    return install is not None and install.ask is not None and not install.ask.on


def _status(answer: object) -> tuple[bool, bool, bool] | None:
    """(key, paired, pair_waiting) from the gateway's status, when it is an object whose `key` and `paired` are both
    true or false; None for anything else. A pairing waits only when `pair_waiting` is true itself."""
    if not isinstance(answer, dict):
        return None
    key, paired = answer.get("key"), answer.get("paired")
    if type(key) is not bool or type(paired) is not bool:
        return None
    return key, paired, answer.get("pair_waiting") is True


def _code(code: int, answer: object) -> str | None:
    """The code from `pair --json`, when it exited 0 and printed exactly {"code": <CODE_RE>, "minutes": 10}; None for
    anything else."""
    if code != 0 or not isinstance(answer, dict) or set(answer) != {"code", "minutes"}:
        return None
    said, minutes = answer["code"], answer["minutes"]
    if not isinstance(said, str) or not CODE_RE.fullmatch(said) or type(minutes) is not int or minutes != CODE_MINUTES:
        return None
    return said


class Ask:
    def __init__(self, deps: "Deps", *, sleep=time.sleep, monotonic=time.monotonic) -> None:
        self._deps = deps
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Condition()
        self._running = False             # a run of Ask's holds the install's claim
        self._kind: Literal["on", "off"] | None = None   # the run going; an off asked for during an on makes it off
        self._claim: Claim | None = None
        self._stop = threading.Event()
        self._run: dict | None = None     # what a run says while it runs; None: the record and the gateway say
        self._error: AskError | None = None     # how the last run failed, shown on what the record says now
        self._wrote = False               # this run turned Ask on in the record, so a failure turns it off again
        self._key_lock = threading.Lock()     # one key given, checked or removed at a time
        self._key_note: KeyNote | None = None
        self._key_looked = False         # a key the gateway held when this manager started was checked once
        self._pair_lock = threading.Lock()     # one code asked of the gateway and kept at a time
        self._code_lock = threading.Lock()
        self._pair_code: tuple[str, float, int] | None = None     # the gateway's code, its deadline on self._monotonic
                                                                    # and the number it was stored under
        self._code_count = 0             # codes stored so far, so a status read knows which codes it may speak for
        self._code_gone = False          # the code held last stopped working; the window offers a new one

    # Public

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def turn_on(self) -> None:
        """run_on() on a thread. A second call while a run of Ask's goes does nothing; runs.Busy while another run
        holds the install's claim."""
        if self._begin():
            threading.Thread(target=self._body, args=(self._turn_on,), name="ask-on", daemon=True).start()

    def run_on(self) -> None:
        if self._begin():
            self._body(self._turn_on)

    def turn_off(self) -> None:
        """run_off() on a thread. While a run turning Ask on goes, that run stops and turns Ask off itself, under
        the same claim; while an off goes, nothing more starts. runs.Busy while another run holds the claim."""
        if self._begin_off():
            threading.Thread(target=self._body, args=(self._turn_off,), name="ask-off", daemon=True).start()

    def run_off(self) -> None:
        """Turn Ask off; while a run of Ask's goes, have it turn Ask off and wait for it to finish."""
        if self._begin_off():
            self._body(self._turn_off)
            return
        with self._lock:
            while self._running:
                self._lock.wait()

    def progress(self) -> dict:
        """What the screen shows: a run's own view while it runs; else the record's and the gateway's, with how the
        last run failed and whether the key saved last went unchecked."""
        with self._lock:
            if self._run is not None:
                return dict(self._run, download=list(self._run["download"])) | self._host_facts()
            error, note = self._error, self._key_note
        with self._code_lock:
            before = self._code_count     # a code stored after this the status read below can't speak for
        view, waiting = self._settled()
        if view["phase"] == "pair" and note is None and self._first_look():
            note = self._look_at_held_key()
        if note in HOLDS_AT_KEY and view["phase"] in ("pair", "on"):      # the key it holds was refused: no pairing
            view = view | {"phase": "key"}
            waiting = None
        return view | {"error": error, "key_note": note} | self._host_facts() \
            | self._shown_code(view["phase"], waiting, before)

    def _host_facts(self) -> dict:
        """Docker's memory in GB (one decimal) and the kind of computer it runs on, for the memory message; the memory
        is None when Docker can't be asked."""
        try:
            info = self._deps.engine.info()
        except EngineError:
            return {"memory_gb": None, "host": "linux"}
        return {"memory_gb": round(info.memory_bytes / GIB, 1), "host": for_words(host_kind(info, self._deps.host_documents))}

    def new_code(self) -> None:
        """Have the gateway make a pairing code, held here with CODE_S ahead of it; a new one replaces the old.
        NotReady unless the gateway waits to be paired; BadAnswer, and no code held, when its answer isn't exactly
        {"code": <CODE_RE>, "minutes": 10}. One code is asked for and kept at a time, so the code held is the one the
        gateway made last."""
        with self._pair_lock:
            if self.progress()["phase"] != "pair":
                raise NotReady()
            try:
                code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_PAIR)
            except gateway_exec.NoGateway:
                raise NotReady() from None
            except (BadAnswer, EngineError):
                self._drop_code(gone=False)      # the gateway may have made a new code, which ends the old one
                raise BadAnswer("The gateway's answer couldn't be used") from None
            said = _code(code, answer)
            if said is None:
                self._drop_code(gone=False)
                raise BadAnswer("The gateway's answer couldn't be used")
            with self._code_lock:
                self._code_count += 1
                self._pair_code = (said, self._monotonic() + CODE_S, self._code_count)
                self._code_gone = False

    def give_key(self, key: str) -> KeyOutcome:
        """Give the gateway this Claude key on set-key's standard input, then have the gateway check it with
        Anthropic: saved; refused, and removed again (refused_kept when the gateway couldn't remove it, which holds Ask
        at the key step); unchecked, and kept, when Anthropic didn't answer, the cap is spent or the answer couldn't be
        read; config, and kept, when the gateway couldn't read its own settings to check it; failed when set-key
        failed or the check found no key.

        Whether the gateway had a key before is read from its own status (never from the phase shown, which a refused
        key holds at the key step). When set-key's exec failed (cut off or timed out), the check always runs and is
        reported: with no key before, it speaks for the key typed; with one before, it may speak for that one, so the
        answer is unsure, after a refused key is removed as ever. A set-key that exited non-zero is followed by the
        gateway's status alone: a key there now that wasn't before was saved, and the check goes on. NotReady unless
        the gateway waits for a key, waits to be paired or is on. What set-key prints is never read."""
        data = (key + "\n").encode()
        key = None
        try:
            with self._key_lock:
                self._ready()
                self._key_looked = True
                had_key = self._holds_key()
                try:
                    code = gateway_exec.give(self._deps.engine, ExecCmd.GW_SET_KEY, data)
                except gateway_exec.NoGateway:
                    raise NotReady() from None
                except (BadAnswer, EngineError):
                    code = None
                data = None
                if code is None:             # cut off: what the gateway holds now decides
                    said = self._checked()
                    if said == "no_key":
                        return "failed"
                    outcome = self._outcome(said)
                    return outcome if not had_key or outcome == "refused_kept" else "unsure"
                if code != 0 and (had_key or not self._holds_key()):
                    return "failed"
                said = self._checked()
                return "failed" if said == "no_key" else self._outcome(said)
        finally:
            data = None

    def _outcome(self, said: Checked | None) -> KeyOutcome:
        """With the key lock held: what the check of the key the gateway holds means, noted for the screen. A refused
        key is removed again, or held at the key step when the gateway can't remove it."""
        if said == "refused":
            if not self._removed():
                self._key_note = "refused_kept"
                return "refused_kept"
            self._key_note = None
            return "refused"
        self._key_note = {"ok": None, "cap_spent": "cap_spent", "billing": "billing",
                          "config": "config"}.get(said, "unchecked")
        return "saved" if said == "ok" else said if said in ("config", "billing") else "unchecked"

    def _first_look(self) -> bool:
        """True once, for the first read that finds the gateway holding a key and not paired: the manager may have
        restarted since it last checked that key. A key given or removed here counts as looked at."""
        with self._lock:
            if self._key_looked:
                return False
            self._key_looked = True
            return True

    def _look_at_held_key(self) -> KeyNote | None:
        """The key the gateway holds, checked once before pairing is offered: refused_held, holding Ask at the key step,
        when Anthropic refuses it. Nothing is removed by a read; the person removes it or pastes another."""
        if not self._key_lock.acquire(blocking=False):
            return None
        try:
            if self._checked() == "refused" and self._key_note is None:
                self._key_note = "refused_held"
            return self._key_note
        finally:
            self._key_lock.release()

    def remove_key(self) -> bool:
        """Have the gateway remove its Claude key: whether there was one. NotReady unless the gateway is up and past
        its name check; BadAnswer when its answer isn't {"removed": true | false}."""
        with self._key_lock:
            self._ready()
            try:
                code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_REMOVE_KEY)
            except gateway_exec.NoGateway:
                raise NotReady() from None
            except EngineError:
                raise BadAnswer("Docker couldn't ask the gateway") from None
            if code != 0 or not isinstance(answer, dict) or set(answer) != {"removed"} \
                    or type(answer["removed"]) is not bool:
                raise BadAnswer("The gateway's answer couldn't be used")
            self._key_note = None
            self._key_looked = True
            return answer["removed"]

    def _drop_code(self, *, gone: bool) -> None:
        with self._code_lock:
            self._pair_code, self._code_gone = None, gone

    def _shown_code(self, phase: Phase, waiting: bool | None, before: int) -> dict:
        """The code and its whole seconds left, in phase `pair` while its deadline is ahead and the gateway says a
        pairing waits. It is dropped once its deadline passes or the gateway says none waits (then `code_gone`), and
        when the gateway says it is paired or Ask is off. A status that couldn't be read (`waiting` None) only hides
        it. `before` is how many codes were stored when the status was read: a code stored after the read began is
        newer than what the read says, so the read neither drops it nor hides it in phase `pair`; only its deadline
        ends it."""
        with self._code_lock:
            newer = self._pair_code is not None and self._pair_code[2] > before
            if newer:
                code, deadline, _ = self._pair_code
                left = deadline - self._monotonic()
                if left <= 0:
                    self._pair_code, self._code_gone = None, True
                elif phase == "pair":
                    return {"code": code, "code_seconds": math.ceil(left)}
                else:
                    return {}
            elif phase in ("on", "off"):
                self._pair_code, self._code_gone = None, False
            elif self._pair_code is not None:
                code, deadline, _ = self._pair_code
                left = deadline - self._monotonic()
                if left <= 0 or waiting is False:
                    self._pair_code, self._code_gone = None, True
                elif phase == "pair" and waiting:
                    return {"code": code, "code_seconds": math.ceil(left)}
            return {"code_gone": True} if self._code_gone and phase == "pair" else {}

    def _ready(self) -> Phase:
        """The phase, when the gateway itself says it waits for a key, waits to be paired, or is on; else NotReady."""
        phase = self.progress()["phase"]
        if phase not in TAKES_A_KEY:
            raise NotReady()
        return phase

    def _holds_key(self) -> bool:
        """The gateway's status says it holds a key; False when it says not, or can't be read."""
        try:
            code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_STATUS)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return False
        status = _status(answer) if code == 0 else None
        return status is not None and status[0]

    def _removed(self) -> bool:
        """Have the gateway remove its key: whether it said {"removed": true | false}, so no key is left."""
        try:
            code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_REMOVE_KEY)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return False
        return code == 0 and isinstance(answer, dict) and set(answer) == {"removed"} and type(answer["removed"]) is bool

    def _checked(self) -> Checked | None:
        """The gateway's check of the key it holds; None when it couldn't be asked or its answer couldn't be read."""
        try:
            return _check(*gateway_exec.ask(self._deps.engine, ExecCmd.GW_CHECK))
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return None

    def _settled(self) -> tuple[dict, bool | None]:
        """Off unless the record says Ask is on. Then the gateway's container: not running is starting; its health
        check starting is the name check, which the first start downloads before it listens; then its own status,
        and one that can't be read keeps the name check. With it, whether the gateway says a pairing waits (None when
        its status wasn't read)."""
        install = read_install(self._deps.state_dir)
        if install is None or not _on(install.ask):
            return _view(kept=_kept(install)), None
        try:
            c = find_service(self._deps.engine, "gateway")
        except EngineError:
            c = None
        if c is None or c.state != "running":
            return _view("starting"), None
        if c.health == "starting":
            return _view("name_check"), None
        try:
            code, answer = gateway_exec.ask(self._deps.engine, ExecCmd.GW_STATUS)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return _view("name_check"), None
        status = _status(answer) if code == 0 else None
        if status is None:
            return _view("name_check"), None
        key, paired, waiting = status
        return _view("key" if not key else "pair" if not paired else "on", key=key, paired=paired), waiting

    # The runs

    def _begin(self) -> bool:
        """Take the install's claim for a run turning Ask on: False (nothing to start) while a run of Ask's own goes;
        runs.Busy while another run holds the claim."""
        with self._lock:
            if self._running:
                return False
            self._claim = self._deps.runs.take("ask")
            self._running, self._kind = True, "on"
            self._stop.clear()
            self._wrote = False
            install = read_install(self._deps.state_dir)        # a pin kept: no download, so it starts there
            self._run = _view("starting" if install is not None and GATEWAY in install.others else "downloading")
            self._error = None
            return True

    def _begin_off(self) -> bool:
        """Take the claim for a run turning Ask off: True when the caller is to run it. While a run turning Ask on
        goes it is stopped, and turns Ask off next; while an off goes, nothing more is asked. runs.Busy while another
        run holds the claim."""
        with self._lock:
            if self._running:
                if self._kind == "on":
                    self._kind = "off"
                    self._stop.set()
                return False
            self._claim = self._deps.runs.take("ask")
            self._running, self._kind = True, "off"
            self._off_view()
            return True

    def _off_view(self) -> None:
        """With self._lock held: the run is an off from here, not stopped, and shown turning off."""
        self._stop.clear()
        self._wrote = False
        self._run = _view("turning_off")
        self._error = None

    def _set(self, **kw) -> None:
        with self._lock:
            self._run = (self._run or _view()) | kw

    def _bytes(self, done: int, total: int) -> None:
        self._set(download=[done, total])

    def _body(self, work) -> None:
        """Run `work` under the run's claim. An off asked for while a turn-on ran takes over here, before the claim
        is given up, so the off finishes and nothing is left running while the record says off."""
        try:
            while True:
                failed = self._attempt(work)
                with self._lock:
                    if work == self._turn_on and self._kind == "off":
                        self._off_view()
                        work = self._turn_off
                        continue
                    self._finish(failed)
                    return
        except BaseException:        # the process is going: its claim isn't left held
            with self._lock:
                self._finish(None)
            raise

    def _finish(self, failed: AskError | None) -> None:
        """With self._lock held: the run is over, and its claim given up."""
        self._run = None
        self._error = failed
        self._running, self._kind = False, None
        self._wrote = False
        if self._claim is not None:
            self._claim.end()
            self._claim = None
        self._lock.notify_all()

    def _attempt(self, work) -> AskError | None:
        """How `work` failed, after backing off a turn-on that turned Ask on in the record; None when it finished,
        was stopped, or an off takes over (which leaves Ask off itself)."""
        failed: AskError | None = None
        try:
            work()
        except _Failed as e:
            failed = e.error
        except _Stopped:
            return None
        except Exception:            # a crash ends the run with words on the screen, never a run left going
            failed = "compose"
        with self._lock:
            off_next = work == self._turn_on and self._kind == "off"
        if off_next:
            return None
        if failed is not None and self._wrote:
            self._back_off()
        return failed

    def _back_off(self) -> None:
        """After a run that turned Ask on in the record failed: Ask off again, as turning it off leaves it, so off is
        off. The gateway's pin stays, so trying again downloads nothing."""
        with contextlib.suppress(Exception):     # nothing more to undo; the record and Docker say where it stopped
            self._stop_services(read_install(self._deps.state_dir))
        with contextlib.suppress(Exception):
            if _on(self._own().ask):
                self._write(lambda ask: replace(ask, on=False))
            self._deps.compose.up()

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise _Stopped()

    def _own(self) -> Install:
        install = read_install(self._deps.state_dir)
        if install is None:              # an adopted install, or none: its gateway is its own files'
            raise _Failed("not_own")
        return install

    def _turn_on(self) -> None:
        deps = self._deps
        install = self._own()
        try:
            info = deps.engine.info()
        except EngineError:
            raise _Failed("compose") from None
        if round(info.memory_bytes / GIB, 1) < NAMES_MEMORY_GB:
            raise _Failed("needs_memory")
        digest = install.others.get(GATEWAY)
        if digest is None:
            digest = self._download(install.release_tag, info.arch)
        elif not self._image_kept(digest):
            self._fetch(digest, install.release_tag)
        self._check_stop()
        self._set(phase="starting")
        now = _iso(deps)
        self._wrote = True
        self._write(lambda ask: AskSetting(True, ask.ollama if ask is not None else None,
                                           ask.turned_on_at if _on(ask) else now), pin=digest)
        self._up()
        if not self._steward_answers():
            raise _Failed("no_answer")

    def _download(self, tag: str, arch: str) -> str:
        """The gateway of the install's own release (not this window's): resolved, pulled by digest and checked
        against that release. An image that fails the check is removed."""
        deps = self._deps
        self._set(phase="downloading")
        try:
            resolved = deps.registry.resolve(GATEWAY_IMAGE, version(tag), arch)
        except RegistryError:          # offline, or an answer that couldn't be used: either way, nothing to pull
            raise _Failed("offline") from None
        self._check_stop()
        self._fetch(resolved.digest, tag)
        return resolved.digest

    def _image_kept(self, digest: str) -> bool:
        """The pinned image is still on this computer: the gateway's container, which Docker never prunes the image of,
        is there and made from it, or else Docker has the image itself (asked by a container of it that is never
        started). Compose's `up` never pulls, so a pin whose image is gone is fetched again first; a container
        removed with its image kept needs no connection."""
        ref = f"{GATEWAY_IMAGE}@{digest}"
        try:
            c = find_service(self._deps.engine, "gateway")
            return (c is not None and c.image == ref) or self._deps.engine.has_image(ref)
        except EngineError:
            return False

    def _fetch(self, digest: str, tag: str) -> None:
        """The gateway pulled by `digest` and checked against the release `tag`. An image that fails the check is
        removed."""
        deps = self._deps
        self._set(phase="downloading")
        try:
            deps.engine.pull(GATEWAY_IMAGE, digest, self._bytes)
        except EngineError as e:
            raise _Failed("disk_full" if no_space(e) else "offline") from None
        self._set(phase="checking")
        try:
            signed.check(deps, GATEWAY_IMAGE, digest, tag)
        except Exception as e:         # not signed, or a check that couldn't be made: either way nothing from it runs
            with contextlib.suppress(EngineError):
                deps.engine.remove_image(f"{GATEWAY_IMAGE}@{digest}")
            raise _Failed("unchecked" if isinstance(e, signed.CouldNotCheck) else "not_signed") from None

    def _turn_off(self) -> None:
        """The gateway (and Ollama on its card, and a model download) stopped before the record says off, so a stop that fails leaves Ask
        shown as it is."""
        self._drop_code(gone=False)
        install = self._own()
        if install.ask is None:
            return
        try:
            self._stop_services(install)
        except (ComposeError, EngineError):
            raise _Failed("compose") from None
        self._write(lambda ask: replace(ask, on=False))
        self._up()
        self._steward_answers()

    # Docker and the project

    def _stop_services(self, install: Install | None) -> None:
        """This window's one-shot model download (which runs its own Ollama, not the one on the card), Ollama on the
        card and the gateway. The one-shot's file stays, so with Ask on again the download shows as stopped and
        pulling again resumes it. EngineError or ComposeError when Docker can't do it."""
        pull = find_service(self._deps.engine, "ollama-pull")
        if pull is not None and pull.state == "running":
            self._deps.engine.stop(pull.id)
        compose = self._deps.compose
        if install is not None and install.ask is not None and install.ask.ollama == "docker":
            compose.stop_service("ollama-gpu")
        compose.stop_service("gateway")

    def _write(self, change, *, pin: str | None = None) -> None:
        try:
            write_ask(self._deps, self._claim, change, pin=pin)
        except NoRecord:
            raise _Failed("not_own") from None
        except WRITE_ERRORS:
            raise _Failed("compose") from None

    def _up(self) -> None:
        try:
            self._deps.compose.up()
        except ComposeError:
            raise _Failed("compose") from None

    def _steward_answers(self) -> bool:
        deadline = self._monotonic() + HEALTH_WAIT_S
        while True:
            self._check_stop()
            try:
                c = find_steward(self._deps.engine)
            except EngineError:
                c = None
            if c is not None and healthy(self._deps.engine, c):
                return True
            if self._monotonic() >= deadline:
                return False
            self._sleep(HEALTH_EVERY_S)
