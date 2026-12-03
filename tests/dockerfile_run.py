"""Run one RUN step of a Dockerfile against stub commands, so a test sees which commands it would run on a machine."""
import re
import subprocess
from pathlib import Path

ARM_IF = 'if [ "$(uname -m)" = aarch64 ]; then'


def run_step(dockerfile: Path, needle: str) -> str:
    """The shell text of the one RUN instruction containing needle, continuation lines joined."""
    steps = []
    for m in re.finditer(r"^RUN ((?:[^\n]*\\\n)*[^\n]*)", dockerfile.read_text(), re.M):
        text = re.sub(r"\s*\\\n\s*", " ", m.group(1))
        if needle in text:
            steps.append(text)
    if len(steps) != 1:
        raise ValueError(f"{len(steps)} RUN steps contain {needle!r} in {dockerfile}")
    return steps[0]


def arm64_segments(script: str) -> tuple[str, str]:
    """The two `if aarch64 ... fi` segments, before and after uv sync."""
    segs = re.findall(re.escape(ARM_IF) + r".*?; fi", script)
    if len(segs) != 2:
        raise ValueError(f"expected two aarch64 segments, found {len(segs)}")
    return segs[0], segs[1]


def _stub(path: Path, name: str, log: Path, tail: str = "") -> None:
    path.write_text(
        "#!/bin/sh\n"
        f'{{ printf "%s" "{name}"; for a in "$@"; do printf "\\037%s" "$a"; done; printf "\\n"; }} >> "{log}"\n'
        f"{tail}exit 0\n")
    path.chmod(0o755)


def trace(script: str, machine: str, tmp: Path, env: dict[str, str] | None = None) -> list[list[str]]:
    """Run script under /bin/sh in tmp with stub uname, apt-get, uv, strip, rm and .venv/bin/python; return the argv log."""
    bindir, log = tmp / "stubs", tmp / "calls.log"
    bindir.mkdir()
    (tmp / ".venv" / "bin").mkdir(parents=True)
    for name in ("uv", "strip", "rm"):
        _stub(bindir / name, name, log)
    _stub(bindir / "apt-get", "apt-get", log, '[ -z "$FAIL_APT" ] || exit 1\n')
    _stub(bindir / "uname", "uname", log, f"echo {machine}\n")
    _stub(tmp / ".venv" / "bin" / "python", ".venv/bin/python", log)
    full = {"PATH": f"{bindir}:/usr/bin:/bin", **(env or {})}
    subprocess.run(["/bin/sh", "-c", script], cwd=tmp, env=full, check=True, capture_output=True)
    return [line.split("\x1f") for line in log.read_text().splitlines()] if log.exists() else []
