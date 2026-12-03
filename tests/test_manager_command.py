"""The one line a friend pastes to start Steward's setup window (scripts/manager_command.py): the release notes print it,
and an update hands on the next release's. It is one command, a launcher of the manager's pinned image that is given
the Docker socket and nothing else: no port, no name, no volume and no network. The window itself is made by the
launcher (tests/test_manager_launch.py), from one fixed spec (tests/test_manager_engine.py)."""
import importlib.util
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("manager_command", ROOT / "scripts" / "manager_command.py")
mc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mc)
line, SOCKET = mc.line, mc.SOCKET
D = "a" * 64
DIGEST = "sha256:" + D
SHELLS = (("powershell", "$([Environment]::GetFolderPath('MyDocuments'))"), ("bash", "$HOME/Documents"))


def test_the_line_is_one_command_a_launcher_that_goes_when_it_is_done():
    """One `docker run --rm ... launch`, so it runs the same in PowerShell and Command Prompt: no second command, and
    no terminal asked for (`-it` fails where there is none)."""
    for shell, _ in SHELLS:
        argv = shlex.split(line(shell, "0.2.0", D))
        assert argv[:3] == ["docker", "run", "--rm"]
        assert argv[-4:] == ["python", "-m", "steward_manager", "launch"]
        assert argv.count("docker") == 1 and argv.count("run") == 1
        assert not {"-it", "-i", "-t", "--name", "--restart", "-d", "--detach"} & set(argv)


def test_the_launcher_is_given_the_socket_and_nothing_else():
    for shell, _ in SHELLS:
        argv = shlex.split(line(shell, "0.2.0", D))
        assert [argv[i + 1] for i, a in enumerate(argv) if a == "-v"] == [f"{SOCKET[shell]}:/var/run/docker.sock"]
        assert argv[argv.index("--network") + 1] == "none"
        assert "--read-only" in argv and argv[argv.index("--cap-drop") + 1] == "ALL"
        assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
        assert not any(a.startswith(("-p", "--publish", "--privileged", "--net=", "--mount", "--volume", "--pid",
                                     "--device", "--user", "--cap-add")) for a in argv)
        assert "steward-manager:/state" not in argv and not any("/data" in a for a in argv)


def test_the_bash_line_is_exactly_the_published_one():
    assert line("bash", "0.2.0", D) == (
        "docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges "
        "-v /var/run/docker.sock:/var/run/docker.sock "
        f"-e STEWARD_WINDOW_DIGEST=sha256:{D} -e \"STEWARD_HOST_DOCUMENTS=$HOME/Documents\" "
        f"ghcr.io/steward-money/steward-manager:0.2.0@sha256:{D} python -m steward_manager launch")


def test_powershell_differs_only_in_the_sockets_path_and_how_it_finds_documents():
    """Docker Desktop on Windows reads //var/run/docker.sock; a single slash is rewritten by the shell's path rules.
    Windows asks .NET for the Documents folder, which OneDrive may have moved."""
    assert line("powershell", "0.2.0", D) == line("bash", "0.2.0", D).replace(
        "-v /var/run/docker.sock:", "-v //var/run/docker.sock:").replace(
        "$HOME/Documents", "$([Environment]::GetFolderPath('MyDocuments'))")
    assert SOCKET == {"powershell": "//var/run/docker.sock", "bash": "/var/run/docker.sock"}


def test_the_line_passes_only_the_windows_digest_and_the_documents_folder():
    for shell, value in SHELLS:
        argv = shlex.split(line(shell, "0.2.0", DIGEST))
        settings = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        assert settings == [f"STEWARD_WINDOW_DIGEST={DIGEST}", f"STEWARD_HOST_DOCUMENTS={value}"]
        assert not any(a.startswith(("--env", "-e=")) for a in argv)


def test_a_line_is_always_pinned_to_a_digest():
    """The launcher makes the window from the digest the line names, so the image it runs and the window's are one."""
    for shell, _ in SHELLS:
        argv = shlex.split(line(shell, "0.2.0", D))
        assert argv[-5] == f"ghcr.io/steward-money/steward-manager:0.2.0@sha256:{D}"
        assert f"STEWARD_WINDOW_DIGEST=sha256:{D}" in argv
        assert line(shell, "0.2.0", DIGEST) == line(shell, "0.2.0", D)
    assert mc.IMAGE == "ghcr.io/steward-money/steward-manager"
    for bad in (None, "", "latest", "sha256:" + "g" * 64):
        with pytest.raises((TypeError, ValueError)):
            line("bash", "0.2.0", bad)
    with pytest.raises(TypeError):
        line("bash", "0.2.0")                   # no line by tag alone


def test_nothing_in_the_line_starts_a_second_command():
    """Outside the one expression the shell fills in (the Documents folder), nothing a shell reads as more than a
    word."""
    for shell, value in SHELLS:
        rest = line(shell, "0.2.0", D).replace(f'"STEWARD_HOST_DOCUMENTS={value}"', "")
        assert re.fullmatch(r"[A-Za-z0-9 _.:@/=-]+", rest), rest


def test_the_script_hands_on_the_managers_own_line():
    """scripts/manager_command.py is a wrapper: the line is steward_manager/pasted.py's, so an update's next line and
    the release notes' line are one line."""
    from steward_manager import pasted
    assert mc.line is not None and mc.line("bash", "0.2.0", DIGEST) == pasted.line("bash", "0.2.0", DIGEST)
    assert mc.IMAGE == pasted.IMAGE and mc.SOCKET == pasted.SOCKET


@pytest.mark.parametrize("version, digest", [
    ("v0.2.0", D), ("0.2", D), ("0.2.0; rm -rf /", D), ("0.2.0 --privileged", D),
    ("0.2.0", "sha256:abc"), ("0.2.0", "a" * 63), ("0.2.0", "A" * 64), ("0.2.0", "a" * 64 + " x"),
])
def test_a_line_is_never_built_from_a_version_or_digest_it_cant_vouch_for(version, digest):
    with pytest.raises(ValueError):
        line("bash", version, digest)


def test_a_line_is_only_for_the_two_shells():
    with pytest.raises(ValueError):
        line("cmd", "0.2.0", D)


def test_the_window_has_one_name_and_the_launcher_one_word():
    from steward_manager import pasted
    assert (pasted.NAME, pasted.LAUNCH, pasted.DIGEST_ENV) == ("steward-manager", "launch", "STEWARD_WINDOW_DIGEST")
