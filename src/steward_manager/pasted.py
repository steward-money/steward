"""The one line a friend pastes to start Steward's setup window, for each shell. The release notes print both, pinned to
the manager's signed index digest (scripts/release_notes.py, through scripts/manager_command.py), and an update hands
on the next release's line. Standard library only and imports nothing of the manager, so release.yml loads this file by
path with the runner's own python3.

The line is one command, so it runs the same in PowerShell and in Command Prompt: a launcher (launch.py) of the
manager's image, always by digest, that goes when it is done (--rm). The launcher is given the Docker socket and
nothing else: no port, no name, no volume, no network, a read-only filesystem, every capability dropped and no new
privileges. It makes the setup window itself, a kept container named NAME, from the one fixed spec in engine.py, and
prints the window's address. Its two settings are the digest the line is pinned to, which the window is made from, and
where the person's Documents folder is, as their own computer names it, so the window can offer a backup folder there:
the shell fills that in (PowerShell asks .NET, which follows OneDrive's move of Documents; bash uses $HOME/Documents;
Command Prompt hands the PowerShell expression on as it is written).
"""
import re
from typing import Literal

IMAGE = "ghcr.io/steward-money/steward-manager"
NAME = "steward-manager"              # the setup window's container, as Docker Desktop lists it
LAUNCH = "launch"                     # `python -m steward_manager launch`: the launcher, not the window
DIGEST_ENV = "STEWARD_WINDOW_DIGEST"  # the digest the line is pinned to, for the launcher to make the window from
# Docker Desktop on Windows takes the socket as //var/run/docker.sock from PowerShell.
SOCKET = {"powershell": "//var/run/docker.sock", "bash": "/var/run/docker.sock"}
DOCUMENTS = {"powershell": "-e \"STEWARD_HOST_DOCUMENTS=$([Environment]::GetFolderPath('MyDocuments'))\"",
             "bash": '-e "STEWARD_HOST_DOCUMENTS=$HOME/Documents"'}
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", re.ASCII)
DIGEST = re.compile(r"(?:sha256:)?([0-9a-f]{64})", re.ASCII)


def line(shell: Literal["powershell", "bash"], version: str, digest: str) -> str:
    """`docker run --rm ... launch` for the shell, of the manager tagged `version` ("0.2.0") and pinned to `digest` (64
    hex, with or without "sha256:"). There is no line by tag alone: a digest that is missing or isn't one is a
    TypeError or a ValueError."""
    if shell not in SOCKET:
        raise ValueError(f"{shell!r} isn't one of {', '.join(SOCKET)}")
    if not VERSION.fullmatch(version):
        raise ValueError(f"{version!r} isn't a version like 0.2.0")
    m = DIGEST.fullmatch(digest)
    if not m:
        raise ValueError(f"{digest!r} isn't a sha256 digest")
    pinned = f"sha256:{m[1]}"
    return (f"docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges "
            f"-v {SOCKET[shell]}:/var/run/docker.sock -e {DIGEST_ENV}={pinned} {DOCUMENTS[shell]} "
            f"{IMAGE}:{version}@{pinned} python -m steward_manager {LAUNCH}")
