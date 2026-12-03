"""A folder on the person's computer, as they type it and as Docker's engine names it (simple install 3b): which folders
Steward may keep backups in, and the two spellings of one folder. Docker is the fake in tests/manager_fakes.py."""
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from steward_manager.engine import EngineInfo, valid_path
from steward_manager.hostpath import (DRIVE_ROOTS, DRIVES, BadFolder, check_folder, drive_roots, host_kind, to_engine,
                                      to_shown)

GIB = 2**30
WSL = EngineInfo(8, 8 * GIB, "amd64", "6.6.87.2-microsoft-standard-WSL2", True)
HYPERV = EngineInfo(8, 8 * GIB, "amd64", "6.10.14-linuxkit", True)

NAME_CHARS = "abcXYZ019 éñüÅ😀-_()${}"      # `$` is a plain character to Windows; only compose reads it specially


@st.composite
def simple_names(draw) -> str:
    """A folder name of letters, digits, accents, emoji and -_()${}, with spaces only inside it."""
    ends = st.sampled_from([c for c in NAME_CHARS if c != " "])
    middle = draw(st.text(alphabet=NAME_CHARS, max_size=12))
    return draw(ends) + middle + (draw(ends) if middle else "")


@st.composite
def windows_paths(draw) -> str:
    """A drive letter, then 1-6 names, each after `\\` or `/`."""
    drive = draw(st.sampled_from("cCdDzZ"))
    names = draw(st.lists(simple_names(), min_size=1, max_size=6))
    seps = draw(st.lists(st.sampled_from("\\/"), min_size=len(names), max_size=len(names)))
    return drive + ":" + "".join(s + n for s, n in zip(seps, names))


def normalise(path: str) -> str:
    """`/` read as `\\`, the drive letter upper case."""
    return path[0].upper() + path[1:].replace("/", "\\")


@settings(max_examples=500)
@given(path=windows_paths())
def test_every_accepted_folder_maps_and_shows_back_exactly(path):
    try:
        engine = check_folder(path, "windows")
    except BadFolder:
        return
    assert engine.startswith("/run/desktop/mnt/host/") and ".." not in engine.split("/")
    assert not any(ord(c) < 32 for c in engine) and valid_path(engine)
    assert engine == to_engine(path, "windows")
    assert to_shown(engine, "windows") == normalise(path)


def test_a_windows_folder_maps_to_docker_desktops_drive_path():
    assert DRIVES == "/run/desktop/mnt/host"
    path = "C:\\Users\\alex\\OneDrive\\Documents\\Steward backups"
    engine = "/run/desktop/mnt/host/c/Users/alex/OneDrive/Documents/Steward backups"
    assert check_folder(path, "windows") == to_engine(path, "windows") == engine
    assert to_shown(engine, "windows") == path
    assert check_folder("d:/Steward/backups/", "windows") == "/run/desktop/mnt/host/d/Steward/backups"


@pytest.mark.parametrize("kind", ["linux", "mac"])
def test_a_posix_folder_is_its_own_engine_path(kind):
    path = "/Users/alex/Documents/Steward backups" if kind == "mac" else "/home/alex/Steward backups"
    assert check_folder(path, kind) == to_engine(path, kind) == to_shown(path, kind) == path
    assert check_folder(path + "/", kind) == path


def test_a_bind_from_outside_the_drives_shows_as_docker_names_it():
    assert to_shown("/home/alex/steward/data", "windows") == "/home/alex/steward/data"


@pytest.mark.parametrize("path, kind, code", [
    ("Documents\\Steward backups", "windows", "relative"), ("\\\\nas\\share\\x", "windows", "unc"),
    ("//nas/share/x", "windows", "unc"), ("C:\\", "windows", "system"), ("D:", "windows", "relative"),
    ("C:\\Windows\\Temp\\x", "windows", "system"), ("c:\\windows", "windows", "system"),
    ("C:\\Program Files\\Steward", "windows", "system"), ("C:\\Program Files (x86)", "windows", "system"),
    ("C:\\ProgramData\\x", "windows", "system"),
    ("C:\\Users", "windows", "system"), ("C:\\Users\\alex\\x.", "windows", "chars"),
    ("C:\\Users\\alex\\x \\y", "windows", "chars"), ("C:\\Users\\alex\\..\\kit", "windows", "chars"),
    ("C:\\Users\\alex\\.\\kit", "windows", "chars"), ("C:\\a\\b|c", "windows", "chars"),
    ("C:\\a\\b:c", "windows", "chars"), ("C:\\a\\b\tc", "windows", "chars"), ("C:\\a\\\\b", "windows", "chars"),
    ("/", "linux", "system"), ("/home", "linux", "system"), ("/etc/steward", "linux", "system"),
    ("/var/lib/docker/volumes/x", "linux", "system"), ("/run/steward", "linux", "system"),
    ("/home/alex/a\nb", "linux", "chars"), ("/home/alex/../kit", "linux", "chars"), ("home/alex", "linux", "relative"),
    ("/Users", "mac", "system"), ("/Library/Steward", "mac", "system"), ("/Applications/x", "mac", "system"),
    ("/opt/steward-backups", "mac", "not_shared"),
    ("C:\\" + "a" * 300, "windows", "long"), ("/home/" + "a" * 240, "linux", "long")])
def test_a_folder_steward_must_not_use_is_refused_with_its_reason(path, kind, code):
    with pytest.raises(BadFolder) as e:
        check_folder(path, kind)
    assert e.value.code == code


@pytest.mark.parametrize("kind", ["linux", "mac"])
@pytest.mark.parametrize("path", ["/state", "/state/", "/state/steward-backups", "/state/steward/backups",
                                  "/state/steward.next/x"])
def test_a_folder_at_the_setup_windows_own_place_is_refused_with_its_own_words(path, kind):
    """/state is where the setup window keeps its project, inside its container. Once compose has read a project, a
    folder of the person's at /state/... and a file of the project's are the same text, and the project is never
    started with a path there (project.manager_only). So such a folder is refused when it is chosen, before anything
    is recorded, and not at every start after."""
    from steward_manager.project import STATE
    assert str(STATE) == "/state"
    with pytest.raises(BadFolder) as e:
        check_folder(path, kind)
    assert e.value.code == "window"


def test_only_state_itself_is_the_windows_place():
    for path in ("/stateful/backups", "/home/alex/state", "/srv/state/backups", "/State-backups"):
        assert check_folder(path, "linux") == path
    assert check_folder("C:\\state\\backups", "windows") == "/run/desktop/mnt/host/c/state/backups"
    with pytest.raises(BadFolder) as e:
        check_folder("/State/x", "mac")             # a Mac's names are case-blind
    assert e.value.code == "window"


def test_no_folder_the_rules_pass_is_one_the_project_check_refuses():
    """The two rules agree: whatever check_folder passes on Linux, bound as the backup folder, is no manager-only
    path, for the project folder and for the one an update writes beside it."""
    from steward_manager.project import manager_only
    for path in ("/home/alex/Steward backups", "/srv/backups", "/mnt/disk/steward", "/stateful/x", "/media/alex/usb/b"):
        source = check_folder(path, "linux")
        config = {"services": {"steward": {"volumes": [{"type": "bind", "source": source, "target": "/backups"}]}}}
        assert manager_only(config, "/state/steward") == [] and manager_only(config, "/state/steward.next") == []
    for path in ("/state/steward-backups", "/state"):
        config = {"services": {"steward": {"volumes": [{"type": "bind", "source": path, "target": "/backups"}]}}}
        assert manager_only(config, "/state/steward") == [("steward", path)]
        with pytest.raises(BadFolder):
            check_folder(path, "linux")


NEVER_BOUND = ["/proc", "/sys", "/dev", "/boot", "/etc", "/var/lib/docker", "/root", "/var/run", "/run"]


@pytest.mark.parametrize("kind", ["linux", "mac"])
@pytest.mark.parametrize("folder", NEVER_BOUND)
def test_a_system_folder_and_anything_in_it_is_refused(folder, kind):
    """/var/run holds docker.sock; /root is the system's own home. On a Mac /var and /etc are /private's."""
    for path in (folder, f"{folder}/steward", f"{folder}/docker.sock"):
        with pytest.raises(BadFolder) as e:
            check_folder(path, kind)
        assert e.value.code == ("root_home" if folder == "/root" else "system"), path
    if kind == "mac" and folder in ("/var/run", "/etc"):
        with pytest.raises(BadFolder) as e:
            check_folder(f"/private{folder}/x", kind)
        assert e.value.code == "system"


@pytest.mark.parametrize("path", ["/Users/alex/Steward backups", "/Volumes/Backup/Steward", "/private/tmp/x",
                                  "/tmp/steward", "/var/folders/ab/x"])
def test_docker_desktops_default_shares_are_usable_on_a_mac(path):
    assert check_folder(path, "mac") == path


@given(sub=st.lists(simple_names(), max_size=3))
def test_the_data_folder_its_parents_and_its_children_are_refused(sub):
    data = "/home/alex/steward/deploy/data"
    for p in ("/home/alex/steward/deploy", data, "/".join([data, *sub])):
        with pytest.raises(BadFolder, match="data"):
            check_folder(p, "linux", data_sources=[data])
    assert check_folder("/home/alex/steward/deploy-backups", "linux", data_sources=[data])


def test_a_windows_data_folder_is_compared_as_the_engine_names_it():
    data = "/run/desktop/mnt/host/c/Users/alex/steward/data"
    with pytest.raises(BadFolder) as e:
        check_folder("C:\\Users\\alex\\Steward", "windows", data_sources=[data])
    assert e.value.code == "data"
    with pytest.raises(BadFolder):
        check_folder("c:/users/ALEX/steward/data/backups", "windows", data_sources=[data])
    assert check_folder("C:\\Users\\alex\\Steward backups", "windows", data_sources=[data, ""])


@pytest.mark.parametrize("desktop, kernel, kind", [
    (True, "6.6.87.2-microsoft-standard-WSL2", "windows"), (True, "5.15.0-WSL2", "windows"),
    (True, "6.10.14-linuxkit", "unknown"), (True, "6.8.0-generic", "linux"),      # no Documents folder says a Mac
    (False, "6.6.87.2-microsoft-standard-WSL2", "linux"), (False, "6.8.0-generic", "linux")])
def test_the_desktop_kind_follows_the_kernel(desktop, kernel, kind):
    assert host_kind(EngineInfo(cpus=8, memory_bytes=2**34, arch="x86_64", kernel=kernel, desktop=desktop)) == kind


# Re-review 2, item 8

@pytest.mark.parametrize("path", ["/run/media/alex/USB/Steward backups", "/run/media/alex/Backup", "/media/alex/USB/x",
                                  "/media/USB"])
def test_a_usb_drive_mounted_under_run_media_or_media_is_usable_on_linux(path):
    """Fedora, Arch and openSUSE mount a USB drive at /run/media/<user>/...; Debian and Ubuntu at /media/<user>/..."""
    assert check_folder(path, "linux") == path


@pytest.mark.parametrize("path", ["/run", "/run/media", "/run/docker.sock", "/run/user/1000", "/run/mediax/alex",
                                  "/var/run/media/alex/USB"])
def test_the_rest_of_run_stays_refused(path):
    with pytest.raises(BadFolder) as e:
        check_folder(path, "linux")
    assert e.value.code == "system", path


@pytest.mark.parametrize("path", ["/Private/etc", "/PRIVATE/var/run/x", "/private/ETC/hosts", "/system/x",
                                  "/library/Steward", "/ETC", "/Var/Run", "/var/lib/Docker/volumes"])
def test_a_mac_compares_system_folders_case_blind(path):
    with pytest.raises(BadFolder) as e:
        check_folder(path, "mac")
    assert e.value.code == "system", path


def test_a_mac_finds_its_default_shares_case_blind():
    assert check_folder("/users/alex/Steward backups", "mac") == "/users/alex/Steward backups"


@pytest.mark.parametrize("kind", ["linux", "mac"])
@pytest.mark.parametrize("path", ["/root", "/root/Steward backups"])
def test_the_root_users_home_is_refused_with_its_own_words(kind, path):
    with pytest.raises(BadFolder) as e:
        check_folder(path, kind)
    assert e.value.code == "root_home"


def test_every_folder_code_has_the_windows_words():
    """Each refusal code has a sentence in the window's FOLDER_ERRORS, and the root user's home says what it is."""
    from typing import get_args

    from steward_manager.hostpath import FolderCode
    text = (Path(__file__).resolve().parents[1] / "web/src/manager/copy.ts").read_text()
    block = text[text.index("export const FOLDER_ERRORS = {"):]
    block = block[:block.index("};")]
    for code in get_args(FolderCode):
        assert f"{code}: " in block, code
    assert "root_home: \"A folder in the root user's home can't be used. Choose a folder of your own, such as one " \
           "in Documents.\"" in block


# Docker Desktop on Hyper-V: a linuxkit kernel, as a Mac's, and the drives under another root

@pytest.mark.parametrize("info, documents, kind", [
    (WSL, None, "windows"), (WSL, "/weird", "windows"),
    (HYPERV, "C:\\Users\\alex\\Documents", "windows"), (HYPERV, "d:/Docs", "windows"),
    (HYPERV, "/Users/alex/Documents", "mac"), (HYPERV, "/Users/alex", "mac"),
    # Only a Mac's own home says a Mac. With no Documents folder, an empty one, the bash line run from WSL
    # (/home/alex) or from Git Bash (/c/Users/alex) on Hyper-V, nothing does.
    (HYPERV, None, "unknown"), (HYPERV, "", "unknown"), (HYPERV, "/home/alex/Documents", "unknown"),
    (HYPERV, "/c/Users/alex/Documents", "unknown"), (HYPERV, "/mnt/c/Users/alex/Documents", "unknown"),
    (HYPERV, "/Users", "unknown"), (HYPERV, "/users/alex/Documents", "unknown"),
    (HYPERV, "Users/alex/Documents", "unknown"), (HYPERV, " /Users/alex/Documents", "unknown"),
    (HYPERV, "/Usersx/alex", "unknown"), (HYPERV, "/tmp/Users/alex", "unknown"),
    # The line pasted into Command Prompt: no shell filled the Documents folder in. It says nothing of the computer,
    # and least of all that it is a Mac.
    (HYPERV, "$([Environment]::GetFolderPath('MyDocuments'))", "unknown"),
    (HYPERV, "$HOME/Documents", "unknown"), (HYPERV, "%USERPROFILE%\\Documents", "unknown"),
    (HYPERV, "$(anything)", "unknown"),
    (WSL, "$([Environment]::GetFolderPath('MyDocuments'))", "windows"),     # the kernel says Windows by itself
    (replace(WSL, desktop=False), "$([Environment]::GetFolderPath('MyDocuments'))", "linux"),
    (HYPERV, "\u0421:\\Users\\alex\\Documents", "unknown"),      # a Cyrillic letter is no drive
    (replace(WSL, desktop=False), "C:\\x", "linux")])
def test_windows_is_told_from_a_mac_by_the_documents_folder_when_the_kernel_cant_say(info, documents, kind):
    assert host_kind(info, documents) == kind
    if documents is None:
        assert host_kind(info) == kind


UNFILLED = "$([Environment]::GetFolderPath('MyDocuments'))"


@pytest.mark.parametrize("documents", [None, "", "/home/alex/Documents", "/c/Users/alex/Documents"])
@pytest.mark.parametrize("path", ["/Users/x", "/tmp/x", "/home/alex/Steward backups", "/c/Users/alex/Backups"])
def test_a_folder_typed_by_hand_is_never_taken_as_it_is_when_nothing_says_a_mac(documents, path):
    """Taken as a Mac's, /Users/x or /tmp/x would be made inside Docker's own VM and called done."""
    kind = host_kind(HYPERV, documents)
    assert kind == "unknown"
    with pytest.raises(BadFolder) as e:
        check_folder(path, kind)
    assert e.value.code == "unproven"
    assert check_folder("C:\\Users\\alex\\Backups", kind, root="/host_mnt") == "/host_mnt/c/Users/alex/Backups"


def test_with_an_unknown_kind_only_a_folder_on_a_drive_is_read_and_any_other_is_unproven():
    """A folder that starts with a drive letter is a Windows folder, to be proved on a drive Docker has
    (backups_folder.place). Anything else would be taken as it is and made inside Docker's VM: refused, with words
    of its own."""
    assert host_kind(HYPERV, UNFILLED) == "unknown"
    for root in DRIVE_ROOTS:
        assert check_folder("C:\\Users\\alex\\Backups", "unknown", root=root) == f"{root}/c/Users/alex/Backups"
        assert check_folder("d:/Steward backups/", "unknown", root=root) == f"{root}/d/Steward backups"
    for path in ("/Users/alex/x", "/Users/alex/Documents/Steward backups", "/home/alex/x", "/opt/x", "Steward backups",
                 "", "\\\\server\\share\\x", UNFILLED + "\\Steward backups", "/"):
        with pytest.raises(BadFolder) as e:
            check_folder(path, "unknown")
        assert e.value.code == "unproven", path
    # A Windows folder is still held to Windows' rules.
    for path, code in (("C:\\Windows\\x", "system"), ("C:\\", "system"), ("C:\\a\\b|c", "chars")):
        with pytest.raises(BadFolder) as e:
            check_folder(path, "unknown")
        assert e.value.code == code
    assert drive_roots(HYPERV, "unknown") == DRIVE_ROOTS
    assert to_shown("/host_mnt/c/Users/alex/X", "unknown") == "C:\\Users\\alex\\X"
    assert to_shown("/Users/alex/X", "unknown") == "/Users/alex/X"


def test_an_unknown_kind_chooses_words_as_windows_and_reads_no_folder_that_way():
    from steward_manager.hostpath import for_words, read_as, to_engine
    assert [for_words(k) for k in ("windows", "mac", "linux", "unknown")] == ["windows", "mac", "linux", "windows"]
    assert read_as("/Users/alex/x", "mac") == "mac" and read_as("C:\\x", "linux") == "linux"
    assert read_as("D:\\x", "unknown") == "windows"
    with pytest.raises(BadFolder):
        read_as("/Users/alex/x", "unknown")
    # A folder already in the record is read as it was when it was recorded; Start asks for proof (runs.bound).
    assert read_as("/Users/alex/x", "unknown", recorded=True) == "mac"
    assert check_folder("/Users/alex/x", "unknown", recorded=True) == "/Users/alex/x"
    assert to_engine("/Users/alex/x", "unknown") == "/Users/alex/x"
    assert to_engine("C:\\Users\\alex\\X", "unknown", "/host_mnt") == "/host_mnt/c/Users/alex/X"


def test_hyper_v_tries_both_drive_roots_and_wsl_only_its_own():
    assert DRIVE_ROOTS == ("/run/desktop/mnt/host", "/host_mnt") and DRIVES == DRIVE_ROOTS[0]
    assert drive_roots(WSL, "windows") == ("/run/desktop/mnt/host",)
    assert drive_roots(HYPERV, "windows") == ("/run/desktop/mnt/host", "/host_mnt")
    assert drive_roots(HYPERV, "mac") == () == drive_roots(replace(WSL, desktop=False), "linux")


def test_a_folder_is_named_under_the_root_it_was_proved_at_and_shown_the_same_either_way():
    assert to_engine("C:\\Users\\alex\\X", "windows", "/host_mnt") == "/host_mnt/c/Users/alex/X"
    assert to_engine("C:\\Users\\alex\\X", "windows") == "/run/desktop/mnt/host/c/Users/alex/X"
    assert check_folder("C:\\Users\\alex\\X", "windows", root="/host_mnt") == "/host_mnt/c/Users/alex/X"
    assert to_shown("/host_mnt/c/Users/alex/X", "windows") == "C:\\Users\\alex\\X" \
        == to_shown("/run/desktop/mnt/host/c/Users/alex/X", "windows")
    assert to_shown("/host_mnt/Users/alex/X", "mac") == "/host_mnt/Users/alex/X"
    assert to_shown("/host_mnt/cc/Users", "windows") == "/host_mnt/cc/Users"        # no drive: as Docker names it


@pytest.mark.parametrize("root", ["/", "/state", "/var/run", "/host_mnt/..", "", "/host_mnt/", "/run/desktop/mnt"])
@pytest.mark.parametrize("kind", ["windows", "mac", "linux"])
def test_no_other_root_is_ever_used(root, kind):
    path = "C:\\Users\\alex\\X" if kind == "windows" else "/Users/alex/X"
    for call in (lambda: to_engine(path, kind, root), lambda: check_folder(path, kind, root=root)):
        with pytest.raises(ValueError) as e:
            call()
        assert not isinstance(e.value, BadFolder)


@st.composite
def odd_windows_paths(draw) -> str:
    """Paths of every shape a person might type on Windows, good and bad."""
    start = draw(st.sampled_from(["C:\\", "c:/", "D:\\", "\\\\server\\", "/c/", "", "C:", "C:\\Windows\\",
                                  "C:\\Users\\", "C:\\Program Files\\", "Z:\\"]))
    names = draw(st.lists(st.text(alphabet=NAME_CHARS + '.:*"\x07', max_size=8), max_size=5))
    return start + draw(st.sampled_from("\\/")).join(names)


@settings(max_examples=500)
@given(path=st.one_of(windows_paths(), odd_windows_paths()), data=st.booleans())
def test_every_folder_rule_holds_under_either_root(path, data):
    """Whatever root a folder is named under, it is refused for the same reason or accepted as the same folder, and
    Steward's own data is found under the root it is under."""
    answers = []
    for root in DRIVE_ROOTS:
        sources = [f"{root}/c/Users/alex/Steward"] if data else []
        try:
            engine = check_folder(path, "windows", data_sources=sources, root=root)
        except BadFolder as e:
            answers.append(("refused", e.code))
        else:
            assert engine.startswith(root + "/") and valid_path(engine) and engine == to_engine(path, "windows", root)
            answers.append(("ok", to_shown(engine, "windows")))
    assert answers[0] == answers[1], path


@pytest.mark.parametrize("root", DRIVE_ROOTS)
def test_stewards_own_data_is_refused_under_the_root_it_is_under(root):
    with pytest.raises(BadFolder) as e:
        check_folder("C:\\Users\\alex\\Steward\\backups", "windows", data_sources=[f"{root}/c/Users/alex/Steward"],
                     root=root)
    assert e.value.code == "data"


def test_stewards_own_data_is_found_whichever_root_names_it():
    """One Windows folder has two names on Hyper-V. A folder named under one root is still Steward's own data when
    Docker names that data under the other."""
    for root, other in (DRIVE_ROOTS, DRIVE_ROOTS[::-1]):
        with pytest.raises(BadFolder) as e:
            check_folder("C:\\Users\\alex\\Steward\\backups", "windows",
                         data_sources=[f"{other}/c/Users/alex/Steward"], root=root)
        assert e.value.code == "data"
