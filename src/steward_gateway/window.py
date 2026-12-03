"""What the setup window asks the gateway (simple-install project 6): is a key set, is Steward paired, is Ollama
answering with the two models. Booleans only: never a key, a token or a code."""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from datetime import datetime

import httpx2

from steward_gateway import pairing
from steward_gateway.config import OLLAMA_APP_URL, GatewayConfig
from steward_gateway.secrets import SecretFileError, api_key, read_private, write_private

WHICH = ("sorting", "scans")
VERSION_RE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}[0-9A-Za-z.+-]{0,24}")
PULL_FILE, CANCEL_FILE, STALE_S = "pull.json", "pull-cancel", 30
HEARTBEAT_S, READ_TIMEOUT_S = 5.0, 900.0   # the heartbeat is well inside STALE_S; hashing a big model can be silent for minutes
PULL_STATES = ("pulling", "done", "failed", "cancelled")


def model_names(cfg: GatewayConfig) -> dict[str, str]:
    return {"sorting": cfg.categorizer_model, "scans": cfg.statement_vision_model}


def _key_set(cfg: GatewayConfig) -> bool:
    try:
        return api_key(cfg) is not None
    except SecretFileError:
        return False


def _paired(cfg: GatewayConfig) -> bool:
    try:
        return read_private(cfg.token_path) is not None
    except (SecretFileError, OSError):
        return False


def _listed(cfg: GatewayConfig, http: httpx2.Client | None) -> set[str] | None:
    """The model names Ollama lists, or None when it doesn't answer. One request, at most two seconds."""
    client = http or httpx2.Client()
    try:
        r = client.get(cfg.ollama_url.rstrip("/") + "/api/tags", timeout=2.0)
        if r.status_code != 200:
            return None
        return {m.get("name") for m in r.json().get("models", [])}
    except (httpx2.HTTPError, ValueError, AttributeError, TypeError):
        return None
    finally:
        if http is None:
            client.close()


def status(cfg: GatewayConfig, now: datetime, *, http: httpx2.Client | None = None) -> dict:
    names = _listed(cfg, http)
    have = names or set()
    models = {which: name in have or f"{name}:latest" in have for which, name in model_names(cfg).items()}
    return {"key": _key_set(cfg), "paired": _paired(cfg), "pair_waiting": pairing.waiting(cfg, now),
            "ollama": {"where": "app" if cfg.ollama_app else "docker", "answering": names is not None,
                       "models": models}}


def ollama_app(*, http: httpx2.Client | None = None) -> dict:
    """Is Ollama's own app answering on the host, and which version. Only Ollama's own reply counts: a router's page
    or any other service on that port is not answering."""
    nothing = {"answering": False, "version": None}
    client = http or httpx2.Client()
    try:
        r = client.get(OLLAMA_APP_URL + "/api/version", timeout=2.0)
        body = r.json() if r.status_code == 200 and len(r.content) <= 4096 else None
    except (httpx2.HTTPError, ValueError):
        return nothing
    finally:
        if http is None:
            client.close()
    version = body.get("version") if isinstance(body, dict) else None
    if isinstance(version, str) and VERSION_RE.fullmatch(version):
        return {"answering": True, "version": version}
    return nothing


def _write_pull(cfg: GatewayConfig, which: str, state: str, done: int, total: int) -> None:
    write_private(cfg.state_dir / PULL_FILE,
                  json.dumps({"which": which, "state": state, "done_bytes": done, "total_bytes": total}))


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def pull(cfg: GatewayConfig, which: str, *, http: httpx2.Client | None = None, clock=time.monotonic) -> dict:
    """Ask Ollama's own app to pull one of the two fixed models, writing progress to PULL_FILE at most once a second.
    Progress only grows and never passes its total. The file CANCEL_FILE ends it: read at each line, and by the
    heartbeat, which closes the stream, so Stop ends a pull within HEARTBEAT_S even while Ollama says nothing."""
    if not cfg.ollama_app:
        return {"ok": False, "why": "not_app"}
    cancel = cfg.state_dir / CANCEL_FILE
    cancel.unlink(missing_ok=True)
    layers: dict[str, list[int]] = {}               # digest -> [completed, total], each only ever raised
    done = total = 0
    lock, stop, cancelled = threading.Lock(), threading.Event(), threading.Event()
    streams: list[httpx2.Response] = []

    def beat() -> None:
        """While the stream is open, rewrite the same values so a silent phase (Ollama hashing every layer after the
        last download) never reads as stopped; and on Stop, close the stream, so the read waiting on it ends."""
        while not stop.wait(HEARTBEAT_S):
            if cancel.exists():
                cancelled.set()
                for r in streams:
                    with contextlib.suppress(Exception):
                        r.close()
                return
            with lock:
                if not stop.is_set():
                    _write_pull(cfg, which, "pulling", done, total)

    def stopped() -> dict:
        cancel.unlink(missing_ok=True)
        return finish("cancelled", "cancelled")

    def finish(state: str, why: str | None) -> dict:
        stop.set()
        with lock:
            _write_pull(cfg, which, state, done, total)
        return {"ok": state == "done", "why": why}

    client = http or httpx2.Client()
    heart = threading.Thread(target=beat, daemon=True)
    try:
        _write_pull(cfg, which, "pulling", 0, 0)
        heart.start()
        last = clock()
        with client.stream("POST", cfg.ollama_url.rstrip("/") + "/api/pull", timeout=httpx2.Timeout(10.0, read=READ_TIMEOUT_S),
                           json={"model": model_names(cfg)[which], "stream": True}) as r:
            streams.append(r)
            if r.status_code != 200:
                return finish("failed", "failed")
            for line in r.iter_lines():
                if cancel.exists() or cancelled.is_set():
                    return stopped()
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("error"):
                    return finish("failed", "failed")
                if msg.get("status") == "success":
                    done = total
                    return finish("done", None)
                digest = msg.get("digest")
                if isinstance(digest, str) and _count(msg.get("total")):
                    layer = layers.setdefault(digest, [0, 0])
                    layer[1] = max(layer[1], _count(msg["total"]))
                    layer[0] = min(max(layer[0], _count(msg.get("completed"))), layer[1])
                    with lock:
                        done, total = sum(v[0] for v in layers.values()), sum(v[1] for v in layers.values())
                if clock() - last >= 1.0:             # any line keeps the file fresh, status-only ones too
                    with lock:
                        _write_pull(cfg, which, "pulling", done, total)
                    last = clock()
        if cancelled.is_set():
            return stopped()
        return finish("failed", "failed")             # the stream ended with no "success"
    except Exception as e:
        if cancelled.is_set():                        # the heartbeat closed the stream for Stop
            return stopped()
        if isinstance(e, (httpx2.ConnectError, httpx2.TimeoutException)):
            return finish("failed", "no_answer")
        if isinstance(e, httpx2.HTTPError):
            return finish("failed", "failed")
        raise
    finally:
        stop.set()
        if http is None:
            client.close()


def pull_status(cfg: GatewayConfig, now: float | None = None) -> dict:
    """PULL_FILE as written. A pull that says "pulling" from a file untouched for STALE_S seconds was left by a
    process that is gone, so it reads "stopped"."""
    path = cfg.state_dir / PULL_FILE
    try:
        data = json.loads(read_private(path) or "")
        age = (time.time() if now is None else now) - path.stat().st_mtime
        if not (isinstance(data, dict) and data.get("which") in WHICH and data.get("state") in PULL_STATES):
            raise ValueError
        out = {"which": data["which"], "state": data["state"], "done_bytes": _count(data.get("done_bytes")),
               "total_bytes": _count(data.get("total_bytes"))}
    except (OSError, ValueError, SecretFileError):
        return {"state": "none"}
    if out["state"] == "pulling" and age > STALE_S:
        out["state"] = "stopped"
    return out


def pull_cancel(cfg: GatewayConfig) -> None:
    write_private(cfg.state_dir / CANCEL_FILE, "")
