"""The setup window's docs: the install guide prints no line to paste and explains each part of the one the release
prints (scripts/manager_command.py), and every line on where the window connects names both hosts it reaches."""
import importlib.util
from pathlib import Path
import re

from steward import __version__
from tests.public_docs import ROOT

_spec = importlib.util.spec_from_file_location("manager_command", ROOT / "scripts" / "manager_command.py")
mc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mc)

FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.S | re.M)


def first_section() -> str:
    text = (ROOT / "docs/quickstart/install.md").read_text(encoding="utf-8")
    start = text.index("## With Docker Desktop")
    return text[start:text.index("\n## ", start + 1)]


def test_the_guide_prints_no_line_to_paste_and_explains_every_part_of_it():
    """The line is pinned to a digest only a release's notes know, so the guide prints none: it links the newest
    release's notes, says how to paste, and explains each part of the line in a table."""
    section = first_section()
    assert not any("docker run" in m[1] for m in FENCE.finditer(section))
    assert "https://github.com/steward-money/steward/releases/latest" in section
    assert "Press Start, type PowerShell, press Enter. Right-click in the window to paste, then press Enter." in section
    table = "\n".join(line for line in section.splitlines() if line.startswith("|"))
    line = mc.line("bash", __version__, "a" * 64)
    for part in ("--rm", "--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "/var/run/docker.sock", "STEWARD_WINDOW_DIGEST", "STEWARD_HOST_DOCUMENTS", "@sha256:", "launch"):
        assert part in line and part in table, part
    assert "stewardmoney.app" not in section


def test_the_kept_windows_claim_is_proven_and_cited_by_the_pages_that_describe_it():
    row = next(l for l in (ROOT / "docs/CLAIMS.md").read_text(encoding="utf-8").splitlines() if 'id="s27"' in l)
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    assert cells[2] == "Secure" and cells[4] == "test" and cells[5] == "proven"
    assert "closes itself after 15 minutes with nothing going and no request that carries its code" in cells[1]
    assert "stops waiting after 30 minutes with no such request" in cells[1]
    assert ("Only the setup window, and the short-lived launcher that makes it, are given Docker's socket."
            in cells[1]) and "only thing given" not in cells[1]
    for proof in ("tests/test_manager_idle.py::test_the_window_closes_after_fifteen_minutes_without_a_tokened_request",
                  "tests/test_manager_idle.py::test_the_window_never_closes_under_a_run_or_one_that_waits_on_a_person",
                  "tests/test_manager_phone.py::test_a_run_that_waits_on_a_person_ends_after_thirty_minutes_with_no_request",
                  "tests/test_manager_phone.py::test_requests_with_the_token_keep_a_waiting_run_going",
                  "tests/test_manager_command.py::test_the_launcher_is_given_the_socket_and_nothing_else",
                  "tests/test_manager_engine.py::test_the_socket_is_given_to_the_window_and_the_launcher_and_to_nothing_else",
                  "tests/test_manager_window.py::test_a_successor_is_made_only_from_a_newer_release_that_verifies"):
        assert proof in cells[3]
    for doc in ("docs/quickstart/install.md", "docs/guides/setup-window.md", "docs/explanations/threat-model.md"):
        assert "CLAIMS.md#s27" in (ROOT / doc).read_text(encoding="utf-8"), doc
    for rid, proof in (("s13", "test_compose_resolves_no_path_only_the_manager_has"),
                       ("p1", "test_the_card_asks_nothing_of_the_network")):
        r = next(l for l in (ROOT / "docs/CLAIMS.md").read_text(encoding="utf-8").splitlines() if f'id="{rid}"' in l)
        assert proof in r, rid


def test_the_pages_say_when_the_window_closes_as_the_code_does():
    """15 minutes with nothing going (server.IDLE_S, never under a run), and 30 for a run that waits on a person
    (runs.WAIT_ON_PERSON_S); the socket is the window's and the launcher's."""
    from steward_manager.runs import WAIT_ON_PERSON_S
    from steward_manager.server import IDLE_S
    assert (IDLE_S, WAIT_ON_PERSON_S) == (15 * 60, 30 * 60)
    threat = (ROOT / "docs/explanations/threat-model.md").read_text(encoding="utf-8")
    boundary = next(line for line in threat.splitlines() if line.startswith("6. **The setup window to Docker.**"))
    assert "The setup window, and the short-lived launcher that makes it, are the only things given Docker's socket." in boundary
    assert "the one component with Docker access" not in threat
    assert "closes itself after 15 minutes with nothing going and no request that carries its code" in boundary
    assert "stops waiting after 30 minutes with no such request" in boundary
    guide = (ROOT / "docs/guides/setup-window.md").read_text(encoding="utf-8")
    assert "The window closes itself after 15 minutes with nothing going" in guide
    assert "waits 30 minutes after you last used the window" in guide and "Turn it on again" in guide
    for doc in ("docs/guides/setup-window.md", "docs/quickstart/install.md", "docs/explanations/threat-model.md",
                "docs/CLAIMS.md"):
        assert "15 minutes without use" not in (ROOT / doc).read_text(encoding="utf-8"), doc


def test_the_by_hand_move_says_what_a_numbered_name_means_without_a_setup_window():
    """The steps in move.md are for an install made by hand: no setup window is there to say anything, and nothing
    of Steward's renames a device. access.md says the same of the window's own step (phone.py's use_name)."""
    move = (ROOT / "docs/guides/move.md").read_text(encoding="utf-8")
    step = next(line for line in move.splitlines() if line.startswith("4. Copy `compose.yml`"))
    assert "remove the old `steward` in the admin console and rename the new device to `steward` there" in step
    assert "Steward renames nothing itself." in step and "has no setup window" in step
    assert "offers to rename" not in move
    access = (ROOT / "docs/guides/access.md").read_text(encoding="utf-8")
    assert "remove the old device in the admin console, rename this one to `steward` and check again" in access
    assert "or use the numbered name instead" in access and "offers to rename" not in access


def test_the_remove_guide_names_the_volume_compose_really_makes():
    """`steward_steward-data` is compose.yml's project name, an underscore, and its data volume's key. The guide's
    name is read from the file, so a rename there can't leave the guide pointing at nothing."""
    import yaml

    from steward_manager import project
    compose = yaml.safe_load((ROOT / "deploy/compose.yml").read_text(encoding="utf-8"))
    # Steward's books are at /data from whatever STEWARD_DATA_VOLUME names, and the setup window's .env names the
    # volume compose.yml declares, with no `name:` of its own: Docker calls it <project>_<key>.
    assert compose["services"]["steward"]["volumes"] == ["${STEWARD_DATA_VOLUME:-./data}:/data"]
    (setting,) = re.findall(r"^STEWARD_DATA_VOLUME=(.+)$", Path(project.__file__).read_text(encoding="utf-8"), re.M)
    assert setting in compose["volumes"] and compose["volumes"][setting] in ({}, None)
    volume = f"{compose['name']}_{setting}"
    assert volume == project.VOLUME == "steward_steward-data"
    guide = (ROOT / "docs/guides/remove.md").read_text(encoding="utf-8")
    assert re.findall(r"`([a-z_-]*steward-data[a-z_-]*)`", guide) == [volume]


def test_the_by_hand_steps_follow_the_docker_desktop_section():
    text = (ROOT / "docs/quickstart/install.md").read_text(encoding="utf-8")
    assert text.index("## With Docker Desktop") < text.index("## By hand, on Linux or a NAS")


def test_every_line_on_where_the_setup_window_connects_names_both_hosts():
    """ghcr.io answers a blob download with a redirect to GitHub's download host, and cosign fetches a blob to read a
    signature, so the setup window reaches that host too. A line that names ghcr.io as where it connects names both."""
    lines = {
        "docs/explanations/privacy.md": "The setup window connects only to ghcr.io",
        "docs/explanations/threat-model.md": "It reaches Docker, ghcr.io",
        "src/steward_manager/verify.py": "The only network it uses is",
    }
    for path, start in lines.items():
        text = (ROOT / path).read_text(encoding="utf-8")
        assert start in text, path
        said = text[text.index(start):].split("\n\n", 1)[0].split("[S20]", 1)[0]
        assert "ghcr.io" in said and "pkg-containers.githubusercontent.com" in said, path
    s20 = next(line for line in (ROOT / "docs/CLAIMS.md").read_text(encoding="utf-8").splitlines() if 'id="s20"' in line)
    assert "connects only to ghcr.io and the GitHub host ghcr.io hands its downloads to" in s20.split(" | ")[1]
