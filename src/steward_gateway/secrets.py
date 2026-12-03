"""Files only the gateway's user may read (spec 9.5): the env file with the API key, the pairing token and the history
key. The gateway refuses a file anyone else can read. Nothing here logs a value."""
from __future__ import annotations

import os
import re
from pathlib import Path

from steward_gateway.config import GatewayConfig


class SecretFileError(RuntimeError):
    """A secret file is readable by others or belongs to someone else. The message says how to fix it."""


def _check_private(path: Path) -> None:
    st = path.stat()
    if st.st_mode & 0o077:
        raise SecretFileError(f"{path} is readable by others. Run: chmod 600 {path}")
    if st.st_uid != os.getuid():
        raise SecretFileError(f"{path} belongs to another user. It must belong to the user the gateway runs as.")


def read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    _check_private(path)
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def api_key(cfg: GatewayConfig) -> str | None:
    return read_env_file(cfg.env_path).get("ANTHROPIC_API_KEY") or None


KEY_SHAPE = re.compile(r"[A-Za-z0-9_-]{20,512}")


class BadKey(ValueError):
    """What was pasted doesn't look like an API key. The message never holds what was pasted."""


def clean_key(raw: str) -> str:
    """A pasted key: trim whitespace, a leading ANTHROPIC_API_KEY=, then one pair of matching quotes."""
    key = raw.strip()
    if key.startswith("ANTHROPIC_API_KEY="):
        key = key[len("ANTHROPIC_API_KEY="):].strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "'\"":
        key = key[1:-1]
    if not KEY_SHAPE.fullmatch(key):
        raise BadKey("That doesn't look like an API key: it should be letters, digits, - and _, 20 to 512 "
                     "characters, with no spaces. Nothing was saved.")
    return key


def set_api_key(cfg: GatewayConfig, key: str) -> None:
    """Put the key in gateway.env, keeping every other line, with mode 600."""
    lines: list[str] = []
    if cfg.env_path.exists():
        _check_private(cfg.env_path)
        lines = cfg.env_path.read_text().splitlines()
    new = f"ANTHROPIC_API_KEY={key}"
    out: list[str] = []
    placed = False
    for line in lines:
        if "=" in line and not line.strip().startswith("#") and line.split("=", 1)[0].strip() == "ANTHROPIC_API_KEY":
            if not placed:      # read_env_file lets the last one win, so the others go
                out.append(new)
                placed = True
            continue
        out.append(line)
    if not placed:
        out.append(new)
    lines = out
    write_private(cfg.env_path, "\n".join(lines) + "\n")


def remove_api_key(cfg: GatewayConfig) -> bool:
    """Drop every ANTHROPIC_API_KEY line from gateway.env, keeping the rest, mode 600. True when one was there."""
    if not cfg.env_path.exists():
        return False
    _check_private(cfg.env_path)
    lines = cfg.env_path.read_text().splitlines()
    kept = [line for line in lines
            if not ("=" in line and not line.strip().startswith("#")
                    and line.split("=", 1)[0].strip() == "ANTHROPIC_API_KEY")]
    if len(kept) == len(lines):
        return False
    write_private(cfg.env_path, "".join(line + "\n" for line in kept))
    return True


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_private(path: Path) -> str | None:
    if not path.exists():
        return None
    _check_private(path)
    return path.read_text().strip() or None
