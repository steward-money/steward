"""Running the machine check on the install the flows act on (targets.current: the manager's own, or one it adopted):
Steward times its jobs in its own container, Docker gives its share of the machine, a throwaway probe of Steward's image
looks for a graphics card, and the rows are built from those (paces.py). The check is saved into Steward (`steward
machine-check save`) and kept in the manager's own volume, so the screen has it after a restart.

On Docker Desktop the volume's free disk is Docker's virtual disk, so the computer's own is read too: one throwaway
container of Steward's own checked image looks at the backup folder's disk, or else the Documents folder's
(Engine.folder_free), and the check shows the smaller figure (facts.docker_facts). Off Docker Desktop no container is
made for it.

Whether this is a laptop: the person's answer, else the browser's battery where its hints describe this machine, else
the screen asks. An answer given while a check runs is applied once it finishes. Nothing here logs."""
import contextlib
import json
import math
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from steward_manager import gateway_exec, targets
from steward_manager.engine import DIGEST_RE, EngineError, EngineInfo, ExecCmd, valid_path
from steward_manager.facts import Hints, docker_facts, gpu, laptop
from steward_manager.hostpath import DRIVES, BadFolder, check_folder, drive_roots, host_kind, to_engine
from steward_manager.paces import MAX_FIGURE_MS, build
from steward_manager.project import Install, _write, read_install
from steward_manager.release import STEWARD_IMAGE
from steward_manager.steward_exec import BadAnswer, run_timing, save_check

if TYPE_CHECKING:
    from steward_manager.server import Deps

KEPT = "machine-check.json"
EVALS = "ask-evals.json"      # the two evals' figures and when they ran, in the manager's volume: numbers only
NAMES_EVAL_S, SORTING_EVAL_S = 300, 600
FIGURE = {"names": "question_p50_ms", "sorting": "batch_ms"}


def _probe_image(target: targets.Target | None, install: Install | None) -> str | None:
    """The image the graphics card probe runs: the manager's own install's, by the digest its record pins (checked when
    it was pulled); an adopted install's by its local image ID; none without an install."""
    if target is not None and target.kind == "adopted":
        return target.container.image_id if DIGEST_RE.fullmatch(target.container.image_id) else None
    return f"{STEWARD_IMAGE}@{install.steward_digest}" if install is not None else None


def _host_free(deps: "Deps", info: EngineInfo, install: Install | None) -> int | None:
    """On Docker Desktop, the bytes free on the person's own disk: where the backup folder is, or else where the
    Documents folder the pasted line names is, looked at by Steward's own image as the record pins it. None off Docker
    Desktop, without a record, and when neither folder gives a figure."""
    if not info.desktop or install is None or not DIGEST_RE.fullmatch(install.steward_digest):
        return None
    kind = host_kind(info, deps.host_documents)
    sources: list[str] = []
    if install.backup_folder:
        with contextlib.suppress(ValueError):       # BadFolder is one: a folder of another shape is no figure
            sources.append(to_engine(install.backup_folder, kind, install.drive_root or DRIVES))
    if deps.host_documents:
        for root in drive_roots(info, kind) or (DRIVES,):
            with contextlib.suppress(BadFolder):
                sources.append(check_folder(deps.host_documents, kind, root=root))
    image = f"{STEWARD_IMAGE}@{install.steward_digest}"
    for source in sources:
        if valid_path(source) and (free := deps.engine.folder_free(image, source)) is not None:
            return free
    return None


def ask_laptop(info: EngineInfo, hints: Hints | None, answer: bool | None, documents: str | None = None) -> bool:
    """The screen asks "Is this a laptop?" only when nothing else says."""
    return laptop(info, hints, answer, documents) is None


def _read_kept(state: Path) -> dict | None:
    try:
        d = json.loads((state / KEPT).read_bytes())
    except (OSError, ValueError):
        return None
    if not (isinstance(d, dict) and d.get("state") in ("measured", "not_measured") and isinstance(d.get("rows"), list)
            and isinstance(d.get("facts"), dict)):
        return None
    return d


def _figure(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= MAX_FIGURE_MS


def _read_evals(state: Path) -> dict:
    """The figures kept from earlier evals: each only in its exact shape, {<figure>: <number>, "at": <text>}."""
    try:
        d = json.loads((state / EVALS).read_bytes())
    except (OSError, ValueError):
        return {}
    d = d if isinstance(d, dict) else {}
    return {k: {f: v[f], "at": v["at"]} for k, f in FIGURE.items()
            if isinstance(v := d.get(k), dict) and _figure(v.get(f)) and isinstance(v.get("at"), str)}


class Checker:
    def __init__(self, deps: "Deps") -> None:
        self._deps = deps
        self._lock = threading.Lock()
        self._saving = threading.Lock()     # one save at a time, so Steward and the kept file end on the same check
        self._running = False
        self._hints: Hints | None = None
        self._ask_source: Callable[[], dict | None] = lambda: None
        self._answer: bool | None = None
        self._data = _read_kept(deps.state_dir)
        self._ask = self._data is not None and self._data["facts"].get("laptop") is None

    # Public

    def set_hints(self, hints: Hints) -> None:
        with self._lock:
            self._hints = hints

    def set_ask(self, source: Callable[[], dict | None]) -> None:
        """Where the check learns about Ask: {"on", "choices", "have"} (have: the sorting model is there), or None when
        Ask is off or this isn't the install the window made."""
        self._ask_source = source

    def kept_evals(self) -> dict:
        """The figures kept from the evals: "names" and "sorting", each present only when there is one."""
        return _read_evals(self._deps.state_dir)

    def status(self) -> dict:
        with self._lock:
            return {"running": self._running, "data": self._data, "ask_laptop": self._ask}

    def start(self) -> None:
        """run() on a thread, with the hints and answer given so far. A second call while one runs does nothing."""
        with self._lock:
            if self._running:
                return
            self._running = True
            hints, answer = self._hints, self._answer
        threading.Thread(target=self._body, args=(hints, answer), name="machine-check", daemon=True).start()

    def run(self, hints: Hints | None, answer: bool | None) -> dict:
        """Time, read, build, save and keep the check; return it. Docker not answering is an EngineError."""
        deps, engine = self._deps, self._deps.engine
        info = engine.info()
        target = targets.current(deps)
        timings = None
        if target is not None:
            with contextlib.suppress(BadAnswer):
                timings = run_timing(engine, target.container)
        install = read_install(deps.state_dir)
        card = gpu(engine, image) if (image := _probe_image(target, install)) else None
        facts = {**docker_facts(info, deps.state_dir, host_free_bytes=_host_free(deps, info, install)),
                 "laptop": laptop(info, hints, answer, deps.host_documents), "gpu": card}
        at = deps.now().isoformat().replace("+00:00", "Z")
        check = build(timings, facts, at, ask=self._ask_view(at))
        self._keep(check, ask=ask_laptop(info, hints, answer, deps.host_documents))
        return check

    def answer_laptop(self, answer: bool) -> None:
        """Keep the person's answer for every check after; put it into the current check and save that again."""
        with self._lock:
            self._answer = answer
            data, running = self._data, self._running
            if data is None or running:      # nothing to update yet, or the run takes it once it finishes
                return
        self._keep({**data, "facts": {**data["facts"], "laptop": answer}}, ask=False)

    # Behind

    def _ask_view(self, at: str) -> dict | None:
        """The source's view of Ask with the evals' figures added: the short names eval, and the short sorting eval
        when the model is there, each run only while Ask is on. A figure that can't be got leaves the one kept."""
        try:
            source = self._ask_source()
        except Exception:        # noqa: BLE001 - a source that fails is Ask not known
            source = None
        if source is None:
            return None
        kept = _read_evals(self._deps.state_dir)
        if source.get("on"):
            runs = [("names", NAMES_EVAL_S)]
            where = source.get("choices") or {}
            if source.get("have") and (where.get("docker") or where.get("app")):
                runs.append(("sorting", SORTING_EVAL_S))
            for name, timeout in runs:
                got = self._eval(name, timeout)
                if got is not None:
                    kept[name] = {FIGURE[name]: got, "at": at}
            with contextlib.suppress(OSError):
                _write(self._deps.state_dir / EVALS, (json.dumps(kept) + "\n").encode(), mode=0o600)
        return {**source, "names": kept.get("names"), "sorting": kept.get("sorting")}

    def _eval(self, name: str, timeout: int) -> float | None:
        figure = FIGURE[name]
        try:
            code, answer = gateway_exec.ask(
                self._deps.engine, ExecCmd.GW_EVAL_NAMES if name == "names" else ExecCmd.GW_EVAL_SORTING,
                timeout_s=timeout)
        except (gateway_exec.NoGateway, BadAnswer, EngineError):
            return None
        value = answer.get(figure) if code == 0 and isinstance(answer, dict) else None
        return value if _figure(value) else None

    def _body(self, hints: Hints | None, answer: bool | None) -> None:
        with contextlib.suppress(Exception):     # Docker gone mid-check: the screen reads `running` false, data as was
            self.run(hints, answer)
        with self._lock:
            self._running = False
            late = self._answer if self._answer != answer else None
        if late is not None:
            self.answer_laptop(late)

    def _keep(self, check: dict, *, ask: bool) -> None:
        deps = self._deps
        with self._saving:
            with contextlib.suppress(OSError):
                _write(deps.state_dir / KEPT, (json.dumps(check) + "\n").encode(), mode=0o600)
            with contextlib.suppress(BadAnswer, EngineError):
                target = targets.current(deps)
                if target is not None:
                    save_check(deps.engine, target.container, check)
            with self._lock:
                self._data, self._ask = check, ask
