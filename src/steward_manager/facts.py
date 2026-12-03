"""What the machine check knows of this machine besides Steward's timings: Docker's share of memory and processors,
the free disk, a graphics card if a throwaway probe can see one, and whether this is a laptop.

The free disk is read where Docker keeps the manager's volume. On Docker Desktop that is Docker's virtual disk, which
reports its own size whatever the computer has left, so the figure there is the smaller of it and the computer's own
(check.py reads that through a folder of the person's), and none when the computer's isn't known.

The browser's hints describe the browser's machine. They count only on Docker Desktop, and only when the browser's OS
is the one Docker Desktop runs on (its kernel says which); a browser on another computer (an SSH tunnel to a NAS)
says nothing about this one."""
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from steward_manager.contract import Gpu
from steward_manager.engine import Engine, EngineError, EngineInfo
from steward_manager.hostpath import host_kind

GIB = 2**30
SMI = ("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits")
MAX_NAME = 80


@dataclass(frozen=True)
class Hints:
    os: Literal["windows", "mac", "linux", "other"] | None
    arch: Literal["x86", "arm"] | None
    cores: int | None
    battery: bool | None


def _gb(n_bytes: float) -> float:
    return round(n_bytes / GIB, 1)


def docker_facts(info: EngineInfo, state: Path, *, host_free_bytes: int | None = None) -> dict:
    """Docker's memory (GiB, one decimal) and processors, and the free disk; None when it can't be read. The disk is
    the one under `state`; on Docker Desktop, the smaller of that and `host_free_bytes`, the computer's own, and None
    when either isn't known."""
    try:
        st = os.statvfs(state)
        disk = _gb(st.f_bavail * st.f_frsize)
    except OSError:
        disk = None
    if info.desktop:
        disk = None if disk is None or host_free_bytes is None else min(disk, _gb(host_free_bytes))
    return {"memory_gb": _gb(info.memory_bytes), "cpus": info.cpus, "disk_free_gb": disk}


def gpu(engine: Engine, image: str) -> Gpu | None:
    """The first graphics card nvidia-smi names in a probe of `image` given the GPU, with its memory in GB; None when
    there is none or the probe fails in any way."""
    try:
        r = engine.probe(image, SMI, gpu=True)
        if r.code != 0:
            return None
        first = r.stdout.decode("utf-8").splitlines()[0]
        name, mib = (part.strip() for part in first.rsplit(",", 1))
        memory = float(mib)
    except (EngineError, ValueError, IndexError):
        return None
    if not name or not name.isprintable() or not math.isfinite(memory) or memory < 0:
        return None
    return {"name": name[:MAX_NAME], "memory_gb": round(memory / 1024, 1)}


def hints_apply(info: EngineInfo, hints: Hints, documents: str | None = None) -> bool:
    """Docker Desktop on Windows with a browser on Windows, or on a Mac with a browser on a Mac (hostpath.host_kind,
    with the Documents folder the pasted line names)."""
    kind = host_kind(info, documents)
    return kind != "linux" and hints.os == kind


def laptop(info: EngineInfo, hints: Hints | None, answer: bool | None, documents: str | None = None) -> bool | None:
    """The person's answer first; then the browser's battery, where its hints describe this machine; else unknown."""
    if answer is not None:
        return answer
    if hints is not None and hints_apply(info, hints, documents):
        return hints.battery
    return None
