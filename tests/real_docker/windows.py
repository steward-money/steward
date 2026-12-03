"""The pasted line in Windows' shells, on a Windows runner with no real Docker: the line from
src/steward_manager/pasted.py is run in Windows PowerShell 5.1, PowerShell 7 and Command Prompt with a stand-in
docker.exe first on PATH. The stand-in is built there from the Go source below (Docker's own CLI is a Go program, so
it reads its command line the same way) and writes down the arguments it was given.

The line is given to each shell as a person's paste is: as the text of a script for the PowerShells, and typed into
Command Prompt's standard input."""
from __future__ import annotations

import ctypes
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from tests.real_docker.harness import Report

STANDIN = r'''package main

import (
	"encoding/json"
	"os"
	"syscall"
	"unicode/utf16"
	"unsafe"
)

func main() {
	var raw []uint16
	for p := unsafe.Pointer(syscall.GetCommandLine()); *(*uint16)(p) != 0; p = unsafe.Add(p, 2) {
		raw = append(raw, *(*uint16)(p))
	}
	out, _ := json.Marshal(map[string]any{"args": os.Args[1:], "raw": string(utf16.Decode(raw))})
	if err := os.WriteFile(os.Getenv("STANDIN_OUT"), out, 0o644); err != nil {
		os.Exit(3)
	}
}
'''
VERSION, DIGEST = "0.2.0", "ab" * 32
DOCUMENTS = "STEWARD_HOST_DOCUMENTS="
BACKUPS = "Steward backups"


def literal_args(line: str) -> list[str]:
    """What docker is given when no shell fills anything in: the line's words after `docker`, quotes taken off."""
    words = shlex.split(line)
    if words[0] != "docker":
        raise ValueError("the line doesn't start with docker")
    return words[1:]


def filled_args(line: str, documents: str) -> list[str]:
    """What docker is given when the shell filled in the Documents folder."""
    args = literal_args(line)
    at = [i for i, a in enumerate(args) if a.startswith(DOCUMENTS)]
    if len(at) != 1:
        raise ValueError("the line names the Documents folder once")
    args[at[0]] = DOCUMENTS + documents
    return args


def documents_value(args: list[str]) -> str | None:
    found = [a[len(DOCUMENTS):] for a in args if a.startswith(DOCUMENTS)]
    return found[0] if len(found) == 1 else None


def my_documents() -> str:
    """The Documents folder as Windows names it now (CSIDL_PERSONAL), which is what .NET's GetFolderPath reads."""
    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) != 0:
        raise RuntimeError("Windows didn't name a Documents folder")
    return buf.value


def build_standin(folder: Path) -> Path:
    (folder / "main.go").write_text(STANDIN, encoding="utf-8")
    (folder / "go.mod").write_text("module standin\n\ngo 1.21\n", encoding="utf-8")
    subprocess.run(["go", "build", "-o", "docker.exe", "."], cwd=folder, check=True)
    return folder / "docker.exe"


def run_line(shell: str, line: str, folder: Path, standin_dir: Path) -> tuple[int, dict | None]:
    """Run the line in one shell, in an empty folder, with the stand-in first on PATH. The exit code and what the
    stand-in wrote, None when it never ran."""
    out = folder / f"{shell}.json"
    out.unlink(missing_ok=True)
    cwd = folder / f"cwd-{shell}"
    cwd.mkdir(exist_ok=True)
    env = {**os.environ, "PATH": f"{standin_dir}{os.pathsep}{os.environ['PATH']}", "STANDIN_OUT": str(out)}
    if shell == "cmd":
        p = subprocess.run(["cmd.exe", "/d", "/q"], input=(line + "\r\nexit\r\n").encode("ascii"), cwd=cwd, env=env,
                           capture_output=True, timeout=120)
    else:
        script = folder / f"{shell}.ps1"
        script.write_text(line + "\r\n", encoding="ascii")
        exe = "powershell.exe" if shell == "powershell-5.1" else "pwsh.exe"
        p = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                           cwd=cwd, env=env, capture_output=True, timeout=120)
    print(f"{shell}: exit {p.returncode}; stderr: {p.stderr.decode('utf-8', 'replace').strip()[:300]}", flush=True)
    return p.returncode, json.loads(out.read_text(encoding="utf-8")) if out.exists() else None


def versions(r: Report) -> None:
    for shell, exe, ask in (("powershell-5.1", "powershell.exe", "$PSVersionTable.PSVersion.ToString()"),
                            ("powershell-7", "pwsh.exe", "$PSVersionTable.PSVersion.ToString()")):
        got = subprocess.run([exe, "-NoProfile", "-Command", ask], capture_output=True, text=True).stdout.strip()
        r.check(f"{shell} is the shell it is named for", got.startswith("5.1" if shell.endswith("5.1") else "7."), got)
    r.note("Command Prompt", subprocess.run(["cmd.exe", "/d", "/c", "ver"], capture_output=True, text=True).stdout.strip())


def three_shells(r: Report, line: str, folder: Path, standin_dir: Path, tag: str) -> dict[str, list[str] | None]:
    documents = my_documents()
    r.note(f"{tag}: Windows names the Documents folder", documents)
    want = {"powershell-5.1": filled_args(line, documents), "powershell-7": filled_args(line, documents),
            "cmd": literal_args(line)}
    got: dict[str, list[str] | None] = {}
    for shell in want:
        code, wrote = run_line(shell, line, folder, standin_dir)
        got[shell] = wrote and wrote["args"]
        if wrote:
            r.note(f"{tag}: {shell} gave docker.exe this command line", wrote["raw"])
        r.equal(f"{tag}: {shell} runs the line and docker exits 0", code if wrote else "docker never ran", 0)
        r.equal(f"{tag}: {shell} gives docker exactly the line's arguments", got[shell], want[shell])
    return got


def manager_reads(r: Report, got: dict[str, list[str] | None], tag: str) -> None:
    """What the setup window makes of the Documents folder each shell handed on (the launcher passes it through)."""
    from steward_manager.backups_folder import documents_problem, suggested
    from steward_manager.engine import EngineInfo, documents_ok
    from steward_manager.hostpath import host_kind, unfilled
    from steward_manager.server import documents_raw, host_documents

    wsl = EngineInfo(cpus=4, memory_bytes=8 * 2**30, arch="amd64", kernel="6.6.87.2-microsoft-standard-WSL2",
                     desktop=True)
    filled, literal = documents_value(got["powershell-5.1"] or []), documents_value(got["cmd"] or [])
    r.equal(f"{tag}: Command Prompt hands on the expression as it is written", literal,
            "$([Environment]::GetFolderPath('MyDocuments'))")
    if literal is not None:
        r.check(f"{tag}: the window takes that text in its shape and knows no shell filled it in",
                documents_ok(literal) and unfilled(literal)
                and documents_raw({"STEWARD_HOST_DOCUMENTS": literal}) == literal
                and documents_problem(literal) == "command_prompt", literal)
        linuxkit = EngineInfo(cpus=4, memory_bytes=8 * 2**30, arch="amd64", kernel="6.10.14-linuxkit", desktop=True)
        r.equal(f"{tag}: with it the computer is Windows on WSL 2, and of unknown kind on Hyper-V",
                (host_kind(wsl, host_documents({"STEWARD_HOST_DOCUMENTS": literal})), host_kind(linuxkit, literal)),
                ("windows", "unknown"))
    if filled is not None:
        r.check(f"{tag}: the window reads PowerShell's Documents folder as a folder on Windows",
                documents_ok(filled) and not unfilled(filled) and documents_problem(filled) is None
                and host_kind(wsl, filled) == "windows", filled)
        r.equal(f"{tag}: and offers the backup folder in it", suggested(filled, "windows"), filled + "\\" + BACKUPS)


def move_documents(folder: Path) -> str | None:
    """Point this user's Documents at a folder with a space and an accent in its name, as a person named so would
    have it. The folder when Windows then names it, else None."""
    target = Path(os.environ["USERPROFILE"]) / "Zoë Okafor" / "Documents"
    target.mkdir(parents=True, exist_ok=True)

    class Guid(ctypes.Structure):
        _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
    # FOLDERID_Documents, {FDD39AD0-238F-46AF-ADB4-6C85480369C7}: Windows' own way to move the folder, as its
    # Properties > Location > Move does.
    documents = Guid(0xFDD39AD0, 0x238F, 0x46AF, (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
    answer = ctypes.windll.shell32.SHSetKnownFolderPath(ctypes.byref(documents), 0, None, ctypes.c_wchar_p(str(target)))
    print(f"SHSetKnownFolderPath answered {answer & 0xFFFFFFFF:#x}; Documents is now {my_documents()}", flush=True)
    return str(target) if my_documents() == str(target) else None


def pasted_line(r: Report) -> None:
    if sys.platform != "win32":
        sys.exit("the pasted-line scenario runs on Windows")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from steward_manager import pasted

    line = pasted.line("powershell", VERSION, DIGEST)
    r.note("the line, as the release notes print it for Windows", line)
    folder = Path(os.environ["RUNNER_TEMP"]) / "pasted-line"
    shutil.rmtree(folder, ignore_errors=True)
    standin_dir = folder / "standin"
    standin_dir.mkdir(parents=True)
    build_standin(standin_dir)
    versions(r)

    got = three_shells(r, line, folder, standin_dir, "Documents as it is")
    r.check("the two PowerShells give docker the same arguments", got["powershell-5.1"] is not None
            and got["powershell-5.1"] == got["powershell-7"], "")
    same = got["cmd"] is not None and got["powershell-5.1"] is not None and len(got["cmd"]) == len(got["powershell-5.1"]) \
        and [i for i, (a, b) in enumerate(zip(got["cmd"], got["powershell-5.1"])) if a != b] \
        == [i for i, a in enumerate(got["cmd"]) if a.startswith(DOCUMENTS)]
    r.check("Command Prompt gives docker the same arguments, all but the Documents folder's value", same, "")
    manager_reads(r, got, "Documents as it is")

    moved = move_documents(folder)
    if moved is None:
        r.skip("Documents in a folder with a space and an accent", "the runner's Windows didn't take the moved "
               "Documents folder")
        return
    got = three_shells(r, line, folder, standin_dir, "Documents with a space and an accent")
    r.check("with a space and an accent, PowerShell's Documents folder arrives whole, as one argument",
            documents_value(got["powershell-5.1"] or []) == moved == documents_value(got["powershell-7"] or []), moved)
    manager_reads(r, got, "Documents with a space and an accent")
