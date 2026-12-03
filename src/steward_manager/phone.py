"""Phone access, from a button: compose.yml's Tailscale sidecar started for the manager's own install, signed in with
Tailscale's own link (never an auth key), the tailnet settings it needs named, and Steward moved once to its address
on the tailnet, https://<name>.ts.net. Turning it off stops the sidecar and puts Steward back on localhost alone; the
sidecar's container and its tailscale-state volume stay, so turning it on again needs no sign-in.

The install record is written before each `compose up`, so a window closed at any step resumes from what the record
and the sidecar say: the profile the record turns on, and the address once it is there. Off means the sidecar is
stopped: a turn-on that fails stops it before the record says off, and a record left half on (the sidecar started, no
address yet) reads as the sidecar's sign-in or settings while the sidecar runs, never as off. The sidecar's image is the one
the project's own compose.yml pins, pulled by that digest. Steward's address moves only to the name the sidecar has
when phone access is turned on; a name that changes later is offered, never taken on its own.

What the sidecar prints and answers is read as untrusted: a sign-in link only when it is Tailscale's own login page,
a name only of the shape <device>.<tailnet>.ts.net. Nothing here logs: the sign-in link and the tailnet's name reach
only GET /api/phone.

A device that Tailscale had to number (steward-1, because another device holds the name steward) stops the first move:
the run waits for the name to be freed, or for the person to go on with the numbered one. The day Tailscale signs the
sidecar out is read from its status, kept in the manager's volume and told to Steward when it changes.

While a run waits on the person (Tailscale's sign-in, or a tailnet setting), it lets the install's claim go, so Stop,
an update, a restore or Ask can go meanwhile; it takes the claim back, and reads the record again, before it changes
anything. While another run holds the claim then, it waits, says which run it waits for, and writes nothing.

A run doesn't wait on a person without limit. Once runs.WAIT_ON_PERSON_S have passed since the wait began with no
request that carries the window's token (the tab was closed), the run ends itself. With phone access half on (no
address yet) it ends as the person's own Not now would: the sidecar stopped, the record without phone access, and
`waited` as its last line, with Turn it on again there to undo it. That line is kept in the manager's volume
(ENDED_FILE) until phone access is next turned on or off, since the window that wrote it closes at once. With phone
access already on (a sign-in that expired) nothing was half done, so it only stops waiting. Then nothing holds the
window open, and it closes as idle.
A failed turn-on that needs the claim back to undo itself waits for it no longer than that either."""
import contextlib
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from steward_manager.compose import ComposeError
from steward_manager.engine import Container, EngineError, ExecCmd, no_space
from steward_manager.hostpath import BadFolder
from steward_manager import notice
from steward_manager.project import PROJECT, Install, PhoneSetting, _write, pinned_tailscale, read_install
from steward_manager.runs import (WAIT_ON_PERSON_S, Busy, Claim, NoRecord, Unfinished, change_install,
                                  rewrite_project)
from steward_manager.start import HEALTH_EVERY_S, HEALTH_WAIT_S
from steward_manager.steward_exec import find_service, find_steward, healthy

if TYPE_CHECKING:
    from steward_manager.server import Deps

LOGIN_RE = re.compile(r"https://login\.tailscale\.com/a/[0-9A-Za-z]{6,64}")
NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net")
ADMIN_DNS = "https://login.tailscale.com/admin/dns"
ADMIN_MACHINES = "https://login.tailscale.com/admin/machines"
Missing = Literal["magic_dns", "https", "approval"]
Phase = Literal["off", "starting", "sign_in", "name_taken", "settings", "waiting", "moving", "on", "renamed",
                "turning_off"]
DEVICE = "steward"
NUMBERED = re.compile(r"steward-[0-9]{1,3}", re.ASCII)      # the name Tailscale gives a second device called steward
EXPIRY_FILE = "phone-expiry.json"                           # in the manager's volume: {"expires": "YYYY-MM-DD" | null}
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
                    re.ASCII)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
# `waited`: the run waited on the person for WAIT_ON_PERSON_S with the window unused, and turned phone access off.
PhoneError = Literal["not_own", "offline", "disk_full", "compose", "no_status", "no_answer", "waited"]
# In the manager's volume: {"ended": "waited" | null}. The window closes as that run ends (the limit comes only with the
# window unused for longer than it stays open), so its line is kept for the window that opens next.
ENDED_FILE = "phone-ended.json"
KEPT_ENDED: PhoneError = "waited"
POLL_S = 2
STATUS_WAIT_S = 60
LOG_TAIL = 60                   # the sidecar's last lines, where Tailscale prints its sign-in link
MAX_TAILNET = 120
MAX_STATUS = 4 * 2**20          # a status with many devices on the tailnet is long, never this long
BACKENDS = frozenset({"NoState", "NeedsLogin", "NeedsMachineAuth", "Stopped", "Starting", "Running"})
SIGNED_IN = frozenset({"Running", "NeedsMachineAuth"})


@dataclass(frozen=True)
class Tailnet:
    """What the sidecar's `tailscale status --json` says: the backend's state, this device's MagicDNS name, the
    tailnet's name, Tailscale's sign-in link, and the settings Steward's address still needs."""
    backend: str
    name: str | None
    tailnet: str | None
    auth_url: str | None
    missing: tuple[Missing, ...]
    key_expiry: str | None = None       # the day (UTC, YYYY-MM-DD) Tailscale signs this device out, when it says one


UNKNOWN = Tailnet("unknown", None, None, None, ())


class NotReported(Exception):
    """The name to move to isn't the one the sidecar reports now, ready for Steward."""


class _Failed(Exception):
    def __init__(self, error: PhoneError) -> None:
        super().__init__(error)
        self.error = error


class _Stopped(Exception):
    """Turning phone access off ends a run that is still turning it on."""


class _Left(_Stopped):
    """The run stopped waiting on a person who didn't come back; nothing was half done, so nothing is undone."""


def _plain(value: str, limit: int) -> str | None:
    """`value` without control or format characters, at most `limit` of what is left; None when nothing is."""
    text = "".join(ch for ch in value if not unicodedata.category(ch).startswith("C"))[:limit]
    return text or None


def parse_status(raw: bytes) -> Tailnet:
    """The sidecar's status. The name is Self.DNSName lowercased without its trailing dot, kept only when it is
    <device>.<tailnet>.ts.net; the sign-in link only when it is Tailscale's login page. Missing settings are named once
    the sidecar is signed in: MagicDNS, HTTPS certificates for this name, and the device's approval. A status of
    another shape is UNKNOWN."""
    if len(raw) > MAX_STATUS:
        return UNKNOWN
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return UNKNOWN
    backend = d.get("BackendState") if isinstance(d, dict) else None
    if backend not in BACKENDS:
        return UNKNOWN
    auth = d.get("AuthURL")
    auth_url = auth if isinstance(auth, str) and LOGIN_RE.fullmatch(auth) else None
    if backend not in SIGNED_IN:
        return Tailnet(backend, None, None, auth_url, ())
    me, tailnet, certs = d.get("Self"), d.get("CurrentTailnet"), d.get("CertDomains")
    if not (isinstance(me, dict) and isinstance(me.get("DNSName"), str) and isinstance(tailnet, dict)
            and isinstance(tailnet.get("Name"), str) and isinstance(tailnet.get("MagicDNSEnabled"), bool)
            and (certs is None or isinstance(certs, list))):
        return UNKNOWN
    dns = me["DNSName"]
    dns = dns.lower().removesuffix(".") if dns.isascii() else ""
    name = dns if NAME_RE.fullmatch(dns) else None
    missing: list[Missing] = []
    if not tailnet["MagicDNSEnabled"]:
        missing.append("magic_dns")
    if name is None or name not in (certs or ()):
        missing.append("https")
    if backend == "NeedsMachineAuth":
        missing.append("approval")
    return Tailnet(backend, name, _plain(tailnet["Name"], MAX_TAILNET), auth_url, tuple(missing),
                   _expiry(me.get("KeyExpiry")))


def _expiry(value: object) -> str | None:
    """Self.KeyExpiry's UTC date, when it is an RFC 3339 time between 2020 and ten years from now; else None."""
    if not (isinstance(value, str) and _STAMP.fullmatch(value)):
        return None
    try:
        at = datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    now = datetime.now(timezone.utc)
    return at.date().isoformat() if 2020 <= at.year and at <= now + timedelta(days=3653) else None


def device(name: str) -> str:
    """The device's own part of a MagicDNS name: "steward-1.tail1234.ts.net" is "steward-1"."""
    return name.split(".", 1)[0]


def kept_expiry(state: Path) -> str | None:
    """The sign-out date kept in EXPIRY_FILE, when it is a date; else None."""
    try:
        d = json.loads((state / EXPIRY_FILE).read_bytes())["expires"]
        if isinstance(d, str) and _DAY.fullmatch(d):
            date.fromisoformat(d)
            return d
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def kept_ended(state: Path) -> PhoneError | None:
    """Why phone access turned itself off, as kept in ENDED_FILE: the one code KEPT_ENDED, or None."""
    try:
        d = json.loads((state / ENDED_FILE).read_bytes())["ended"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return KEPT_ENDED if isinstance(d, str) and d == KEPT_ENDED else None


def login_from_logs(text: str) -> str | None:
    """The last of the sidecar's words that is Tailscale's sign-in link, whole."""
    return next((w for w in reversed(text.split()) if LOGIN_RE.fullmatch(w)), None)


def address_of(name: str) -> str:
    """Steward's address at a MagicDNS name: https://<name>. ValueError for a name of another shape."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError("not a MagicDNS name")
    return "https://" + name


def _view(phase: Phase = "off", **kw) -> dict:
    """In phase `waiting`, what phone access waits for: `busy`, the run that holds the install's claim, or
    `unfinished`, the update or the restore that waits to be finished."""
    return {"phase": phase, "error": None, "login_url": None, "tailnet": None, "missing": [], "address": None,
            "name": None, "busy": None, "unfinished": None, "device": None, "key_expiry": None} | kw


def _iso(deps: "Deps") -> str:
    return deps.now().isoformat().replace("+00:00", "Z")


class Phone:
    def __init__(self, deps: "Deps", *, sleep=time.sleep, monotonic=time.monotonic) -> None:
        self._deps = deps
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Condition()
        self._running = False            # a run of phone access's holds the install's claim
        self._kind: Literal["on", "off"] | None = None    # the run going; an off asked for during an on makes it off
        self._claim: Claim | None = None
        self._stop = threading.Event()
        self._run: dict | None = None    # what a run says while it runs; None: the record and the sidecar say
        self._error: PhoneError | None = None   # how the last run failed, shown on what the record says now
        self._numbered_ok = False        # the person chose to go on with the numbered name
        self._last: Tailnet | None = None       # the last status read
        self._waiting_since: tuple[float, float] | None = None     # when the run began to wait on the person

    # Public

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def turn_on(self) -> None:
        """run_on() on a thread. A second call while one runs does nothing; runs.Busy while another run holds the
        install's claim."""
        if self._begin("starting"):
            threading.Thread(target=self._body, args=(self._on,), name="phone-on", daemon=True).start()

    def run_on(self) -> None:
        if self._begin("starting"):
            self._body(self._on)

    def recheck(self) -> None:
        """Check again: a run that waits on Tailscale asks it again within POLL_S; with none, one resumes."""
        self.turn_on()

    def use_name(self) -> None:
        """Go on with the numbered name the sidecar got, when the run waits on that choice; NotReported otherwise."""
        with self._lock:
            if not (self._running and self._run is not None and self._run["phase"] == "name_taken"):
                raise NotReported()
            self._numbered_ok = True

    def move_to(self, name: str) -> None:
        """Move Steward to `name`, on a thread, when it is the name the sidecar reports now and its address is ready;
        NotReported otherwise, and nothing changes. runs.Busy while another run holds the install's claim; the name
        and the record are read under it."""
        if not self._begin("moving"):
            return                       # a run of phone access's goes: nothing is moved beside it
        try:
            found = self._status()
            if found is None or found[1].name != name or found[1].backend != "Running" or found[1].missing:
                raise NotReported()
            install = read_install(self._deps.state_dir)
            if install is None or install.phone is None:
                raise NotReported()
        except BaseException:
            self._end()
            raise
        threading.Thread(target=self._body, args=(lambda: self._move(name),), name="phone-move", daemon=True).start()

    def turn_off(self) -> None:
        """run_off() on a thread. While a run turning it on goes, that run stops and turns it off itself, under the
        same claim (taken back here when it was let go for a sign-in); while an off goes, nothing more starts.
        runs.Busy while another run holds the claim."""
        if self._begin_off():
            threading.Thread(target=self._body, args=(self._off,), kwargs={"back_off": False}, name="phone-off",
                             daemon=True).start()

    def run_off(self) -> None:
        """Turn phone access off; while a run of its own goes, have it turn phone access off and wait for it."""
        if self._begin_off():
            self._body(self._off, back_off=False)
            return
        with self._lock:
            while self._running:
                self._lock.wait()

    def progress(self) -> dict:
        """What the screen shows: a run's own view while it runs; else the record's and the sidecar's, with how the
        last run failed, or the ended wait an earlier window kept. Phone access on: the sidecar asked whether its
        sign-in expired or its name changed. Half on (the sidecar started, no address yet): its sign-in or its
        settings while it runs, so Turn off is still offered; off once it is stopped."""
        with self._lock:
            if self._run is not None:
                return self._seen(dict(self._run, missing=list(self._run["missing"])))
            error = self._error
        return self._seen(self._settled() | {"error": error or kept_ended(self._deps.state_dir)})

    def _seen(self, view: dict) -> dict:
        """`view` with the device's name and sign-out date from the last status read; none while phone access is off."""
        t = self._last
        if view["phase"] in ("off", "starting") or t is None or t.name is None:
            return view | {"device": None, "key_expiry": None}
        return view | {"device": device(t.name), "key_expiry": t.key_expiry}

    def _settled(self) -> dict:
        install = read_install(self._deps.state_dir)
        if install is None or install.phone is None:
            return _view()
        address = install.phone.address
        c = self._sidecar()
        t = self._ask(c) if c is not None else None
        if address is None:
            if c is None:
                return _view()
            if t is not None and t.backend == "NeedsLogin":
                return _view("sign_in", login_url=self._login(c, t))
            return _view("settings", tailnet=t.tailnet if t else None, missing=list(t.missing) if t else [])
        if t is None:
            return _view("on", address=address)
        view = _view("on", address=address, tailnet=t.tailnet, name=t.name)
        if t.backend == "NeedsLogin":
            return view | {"phase": "sign_in", "login_url": self._login(c, t)}
        if t.name is not None and address_of(t.name) != address:
            return view | {"phase": "renamed"}
        return view

    # The runs

    def _begin(self, phase: Phase) -> bool:
        """Take the install's claim for a run: False (nothing to start) while a run of phone access's goes;
        runs.Busy while another run holds the claim."""
        with self._lock:
            if self._running:
                return False
            self._claim = self._deps.runs.take("phone")
            self._running, self._kind = True, "on"
            self._stop.clear()
            self._run = _view(phase)
            self._error = None
            self._keep_ended(None)
            self._numbered_ok = False
            return True

    def _begin_off(self) -> bool:
        """Take the claim for a run turning phone access off: True when the caller is to run it. While a run turning
        it on (or moving Steward) goes, that run is stopped and turns it off next; while an off goes, nothing more is
        asked. runs.Busy while another run holds the claim."""
        with self._lock:
            if self._running:
                if self._kind == "on":
                    if not self._claim.take_back():      # let go for a sign-in, and another run holds it now
                        raise self._deps.runs.refusal() or Busy()
                    self._kind = "off"
                    self._stop.set()
                return False
            self._claim = self._deps.runs.take("phone")
            self._running, self._kind = True, "off"
            self._off_view()
            return True

    def _off_view(self) -> None:
        """With self._lock held: the run is an off from here, not stopped, and shown turning off."""
        self._stop.clear()
        self._run = _view("turning_off")
        self._error = None
        self._keep_ended(None)

    def _set(self, **kw) -> None:
        with self._lock:
            self._run = (self._run or _view()) | kw

    def _body(self, work, *, back_off: bool = True) -> None:
        """Run `work` under the run's claim. An off asked for while a turn-on ran takes over here, before the claim
        is given up, so the off finishes and the sidecar isn't left running while the record says off."""
        try:
            while True:
                try:
                    self._hold()
                except _Stopped:         # stopped while it waited for the claim: it changes nothing more
                    with self._lock:
                        self._finish(None)
                    return
                failed = self._attempt(work, back_off)
                with self._lock:
                    if work != self._off and self._kind == "off":
                        self._off_view()
                        work, back_off = self._off, False
                        continue
                    self._finish(failed)
                    return
        except BaseException:        # the process is going: its claim isn't left held
            with self._lock:
                self._finish(None)
            raise

    def _finish(self, failed: PhoneError | None) -> None:
        """With self._lock held: the run is over, and its claim given up. A wait that ended at its limit is kept in
        the volume too: the window closes next, and the one opened after it says why phone access is off."""
        self._run = None
        self._error = failed
        if failed == KEPT_ENDED:
            self._keep_ended(failed)
        self._running, self._kind = False, None
        if self._claim is not None:
            self._claim.end()
            self._claim = None
        self._lock.notify_all()

    def _attempt(self, work, back_off: bool) -> PhoneError | None:
        failed: PhoneError | None = None
        try:
            work()
        except _Failed as e:
            failed = e.error
        except _Stopped:
            return None
        except Exception:            # a crash ends the run with words on the screen, never a run left going
            failed = "compose"
        with self._lock:
            off_next = work != self._off and self._kind == "off"
        if off_next:                 # the off that takes over leaves phone access off itself
            return None
        if failed is not None and back_off:
            self._back_off()
        return failed

    def _end(self) -> None:
        """A run that never started: its claim given up, nothing shown of it."""
        with self._lock:
            error = self._error
            self._finish(error)

    def _back_off(self) -> None:
        """After a run turning it on failed with the record half on: the sidecar stopped, then the record and the
        project without phone access, so off is off. The sidecar's container and tailscale-state stay, so turning it
        on again needs no sign-in. A stop that fails leaves the record half on, which progress() shows as it is. So
        does a claim that can't be taken back within WAIT_ON_PERSON_S (an update or a restore holds it, or waits for
        the person's Finish): the back-off gives up, so it never holds the window open."""
        try:
            give_up = self._monotonic() + WAIT_ON_PERSON_S
            while not self._back():
                if self._stop.is_set() or self._monotonic() >= give_up:
                    return
                self._sleep(POLL_S)
            install = read_install(self._deps.state_dir)
            if install is None or install.phone is None or install.phone.address is not None:
                return
            self._deps.compose.stop_service("tailscale")
            self._write(None)
            self._keep_expiry(None)
        except Exception:            # nothing more to undo; the record and the sidecar say where it stopped
            pass

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise _Stopped()

    def _wait_on_person(self) -> None:
        """The install's claim let go while the run waits for a sign-in or a setting; an off asked for already keeps
        it, to turn phone access off."""
        with self._lock:
            if not self._stop.is_set():
                self._claim.let_go()

    def _back(self) -> bool:
        """The claim taken back before the run changes anything again. While another run holds it, or an update or
        a restore waits to be finished, the screen says which, and False."""
        if self._claim.take_back():
            return True
        refused = self._deps.runs.refusal()
        self._set(phase="waiting", busy=refused.who if isinstance(refused, Busy) else None,
                  unfinished=refused.who if isinstance(refused, Unfinished) else None, login_url=None, missing=[])
        return False

    def _hold(self) -> None:
        """Wait, saying so, until the run holds the claim again; nothing is changed meanwhile. _Stopped when the run
        is stopped while it waits (an off asked for takes the claim back first, so it never waits here)."""
        while not self._back():
            if self._stop.is_set():
                raise _Stopped()
            self._sleep(POLL_S)

    def _own(self) -> Install:
        install = read_install(self._deps.state_dir)
        if install is None:              # an adopted install, or none: its way in is its own files'
            raise _Failed("not_own")
        return install

    def _on(self) -> None:
        deps = self._deps
        install = self._own()
        phone = install.phone
        if phone is None or phone.address is None:
            try:
                repo, digest = pinned_tailscale(deps.state_dir / PROJECT / "compose.yml")
            except ValueError:
                raise _Failed("compose") from None
            try:
                deps.engine.pull(repo, digest, lambda done, total: None)
            except EngineError as e:
                raise _Failed("disk_full" if no_space(e) else "offline") from None
            phone = phone or PhoneSetting(None, _iso(deps))
            self._write(phone)
        else:
            self._write(phone, record=False)     # resuming a move the record already made
        self._up()
        t = self._ready(ask_name=phone.address is None)
        if phone.address is None:
            self._move(t.name)
        elif address_of(t.name) == phone.address:
            self._set(phase="moving", address=phone.address, name=t.name)
            self._answering(phone)
        # else the name changed: progress() offers the new one

    def _ready(self, *, ask_name: bool = False) -> Tailnet:
        """Ask the sidecar every POLL_S until it is signed in with nothing missing. Signing in and the settings wait
        as long as the window is in use, with the install's claim let go; it is taken back once nothing is missing, and
        while another run holds it, the sidecar is asked again until it can be. No answer at all for STATUS_WAIT_S is
        `no_status`. With `ask_name`, a numbered name (a second device called steward on the tailnet) waits on the
        person too, until the name is steward, or they choose to go on with it. An update or a restore that waits to
        be finished waits on the person as well. Each such wait ends at _left_waiting()'s limit."""
        deadline = self._monotonic() + STATUS_WAIT_S
        self._waiting_since = None
        while True:
            self._check_stop()
            on_person = False
            found = self._status()
            if found is None or found[1].backend not in ("NeedsLogin", *SIGNED_IN):
                if self._monotonic() >= deadline:
                    raise _Failed("no_status")
            else:
                c, t = found
                deadline = self._monotonic() + STATUS_WAIT_S
                if t.backend == "NeedsLogin":
                    self._wait_on_person()
                    self._set(phase="sign_in", login_url=self._login(c, t), tailnet=None, missing=[], busy=None,
                              unfinished=None)
                    on_person = True
                elif (ask_name and t.name is not None and NUMBERED.fullmatch(device(t.name))
                      and not self._numbered_ok):
                    self._wait_on_person()
                    self._set(phase="name_taken", login_url=None, tailnet=t.tailnet, missing=[], busy=None,
                              unfinished=None)
                    on_person = True
                elif t.missing or t.name is None:
                    self._wait_on_person()
                    self._set(phase="settings", login_url=None, tailnet=t.tailnet, missing=list(t.missing),
                              busy=None, unfinished=None)
                    on_person = True
                elif self._back():
                    self._set(login_url=None, tailnet=t.tailnet, missing=[], name=t.name, busy=None,
                              unfinished=None)
                    return t
                else:       # another run's turn (it ends by itself), or one that waits for the person's Finish
                    with self._lock:
                        on_person = bool(self._run and self._run["unfinished"])
            self._left_waiting(on_person)
            self._sleep(POLL_S)

    def _left_waiting(self, on_person: bool) -> None:
        """Called at each look of a run that may wait on the person. The wait is timed from when it began, and from
        the last request that carried the window's token, whichever is later; at WAIT_ON_PERSON_S the run ends.
        Half on (no address in the record yet) and with the claim taken back: `waited`, whose back-off stops the
        sidecar and writes the record without phone access. Otherwise (phone access already on, or another run holds
        the claim just then) the run only stops waiting and nothing changes. With no Idle (under pytest and the e2e
        server the window never closes) there is no limit."""
        idle = self._deps.idle
        if not on_person or idle is None:
            self._waiting_since = None
            return
        if self._waiting_since is None:
            self._waiting_since = idle.mark()
        if min(idle.elapsed(self._waiting_since), idle.unused_for()) < WAIT_ON_PERSON_S:
            return
        install = read_install(self._deps.state_dir)
        half_on = install is not None and install.phone is not None and install.phone.address is None
        if half_on and self._claim.take_back():
            raise _Failed("waited")
        raise _Left()

    def _move(self, name: str) -> None:
        """Steward's address to https://<name>: the record, the project, one `up` that recreates Steward, and Steward
        answering. When it doesn't, the project goes back to localhost and it is `no_answer`, and _back_off() then
        stops the sidecar. When phone access was turned on is the record's, read under the claim."""
        install = self._own()
        if install.phone is None:
            raise _Failed("not_own")
        phone = PhoneSetting(address_of(name), install.phone.turned_on_at)
        self._set(phase="moving", address=phone.address, name=name)
        self._write(phone)
        try:
            self._up()
        except _Failed:              # Steward never took the address: localhost back, as when it doesn't answer
            with contextlib.suppress(_Failed):
                self._localhost(phone)
            raise
        self._answering(phone)

    def _answering(self, phone: PhoneSetting) -> None:
        if self._steward_answers():
            return
        self._localhost(phone)
        raise _Failed("no_answer")

    def _localhost(self, phone: PhoneSetting) -> None:
        self._write(PhoneSetting(None, phone.turned_on_at))
        self._up()

    def _off(self) -> None:
        """The sidecar stopped before the record says off, so a stop that fails leaves phone access shown as it is."""
        self._own()
        try:
            self._deps.compose.stop_service("tailscale")
        except ComposeError:
            raise _Failed("compose") from None
        self._write(None)
        self._keep_expiry(None)
        self._up()
        self._steward_answers()

    # Docker and the project

    def _write(self, phone: PhoneSetting | None, *, record: bool = True) -> None:
        """The record as it is now with only this phone setting changed, then the project from it, under the run's
        claim (with `record` False, the project alone from the record as it is). The project's own compose.yml and
        serve.json are kept as its release wrote them."""
        try:
            if record:
                change_install(self._deps, self._claim, lambda install: replace(install, phone=phone))
            else:
                rewrite_project(self._deps, self._claim)
        except NoRecord:
            raise _Failed("not_own") from None
        except (OSError, ValueError, BadFolder, EngineError):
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

    def _status(self) -> tuple[Container, Tailnet] | None:
        """The status of this window's own sidecar, when it runs and answers with one of the expected shape."""
        c = self._sidecar()
        t = self._ask(c) if c is not None else None
        return None if t is None else (c, t)

    def _sidecar(self) -> Container | None:
        """This window's own sidecar, when it runs."""
        try:
            c = find_service(self._deps.engine, "tailscale")
        except EngineError:
            return None
        return c if c is not None and c.state == "running" else None

    def _ask(self, c: Container) -> Tailnet | None:
        try:
            r = self._deps.engine.exec(c.id, ExecCmd.TS_STATUS)
        except EngineError:
            return None
        t = parse_status(r.stdout) if r.code == 0 else UNKNOWN
        if t.backend == "unknown":
            return None
        self._last = t
        if t.backend in SIGNED_IN:
            self._keep_expiry(t.key_expiry)
        return t

    def _keep_expiry(self, expires: str | None) -> None:
        """The sign-out date kept in EXPIRY_FILE and told to Steward, when it is not the one kept. Best effort."""
        state = self._deps.state_dir
        if expires == kept_expiry(state):
            return
        try:
            _write(state / EXPIRY_FILE, (json.dumps({"expires": expires}) + "\n").encode())
        except OSError:
            return
        notice.send(self._deps)

    def _keep_ended(self, ended: PhoneError | None) -> None:
        """ENDED_FILE says `ended`, when it doesn't already: KEPT_ENDED as its run ends, None at the next turn-on or
        off. Best effort: a write that fails loses only the line."""
        state = self._deps.state_dir
        if ended == kept_ended(state):
            return
        with contextlib.suppress(OSError):
            _write(state / ENDED_FILE, (json.dumps({"ended": ended}) + "\n").encode())

    def _login(self, c: Container, t: Tailnet) -> str | None:
        """Tailscale's sign-in link, from what the sidecar printed last, else from its status."""
        try:
            text = self._deps.engine.logs(c.id, LOG_TAIL)
        except EngineError:
            text = ""
        return login_from_logs(text) or t.auth_url
