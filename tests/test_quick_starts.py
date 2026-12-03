"""The install quick start and the docs index: short numbered steps, compose's own commands, and a
link to every public page."""
import re

from tests.public_docs import ROOT, public_docs

DEMO_COMPOSE = ROOT / "deploy/compose.demo.yml"
INSTALL, INDEX = (ROOT / "docs/quickstart/install.md", ROOT / "docs/README.md")


def test_a_quick_start_is_numbered_steps_with_no_tables_and_an_end():
    lines = INSTALL.read_text().splitlines()
    assert sum(1 for line in lines if re.match(r"\d+\. ", line)) >= 3
    # The one table is the Docker Desktop section's part-by-part table of the pasted line.
    section = "\n".join(lines[lines.index("## With Docker Desktop"):lines.index("## By hand, on Linux or a NAS")])
    assert not any(line.startswith("|") for line in "\n".join(lines).replace(section, "").splitlines())
    assert "## What you have now" in lines


def test_the_demo_compose_points_at_the_sample_household():
    header = "\n".join(DEMO_COMPOSE.read_text().splitlines()[:3])
    assert "sample household" in header and "docs/quickstart/install.md" in header
    assert not (ROOT / "docs" / "quickstart" / "demo.md").exists()


def test_install_runs_the_compose_header_commands():
    """compose.yml's header lines 2-5 each hold a command, then two or more spaces, then a note."""
    header = (ROOT / "deploy/compose.yml").read_text().splitlines()[1:5]
    commands = [re.split(r"\s{2,}", line.lstrip("# ").strip())[0] for line in header]
    assert len(commands) == 4
    assert [c for c in commands if c not in INSTALL.read_text()] == []


def test_install_shows_its_key_moments_and_the_requirements():
    text = INSTALL.read_text()
    assert text.startswith("# Install for your household")
    assert all(f"screenshots/{n}.png" in text for n in ("signin", "first-run", "ready", "home"))
    assert all(s in text for s in ("x86_64", "arm64", "not yet tested on a Mac", "Docker Engine 24", "Compose 2.24", "2 GB", "4 GB", "Podman"))


def test_the_index_links_every_public_doc_and_names_the_gpu_guide():
    text = INDEX.read_text()
    want = [p for p in public_docs() if p.parent != ROOT and p != INDEX]
    assert [str(p) for p in want if p.relative_to(INDEX.parent).as_posix() not in text] == []
    assert "Speed up the gateway with a GPU" in text


def test_install_needs_no_data_folder_and_no_tailscale_key_file():
    text = INSTALL.read_text()
    assert "sudo chown" not in text and text.count("TS_AUTHKEY") <= 1     # at most the one optional key-file line
    assert "docker compose logs tailscale" in text and "docker compose exec steward steward setup" in text
    assert text.index("STEWARD_BASE_URL=https://steward.") < text.index("docker compose exec steward steward setup")


def test_what_you_have_now_says_this_computer_only_for_docker_desktop():
    text = INSTALL.read_text()
    section = text.split("## What you have now")[1].split("\n## ")[0]
    assert "localhost:8420" in section and "[S13]" in section
    assert "by-hand" in section
    assert "localhost:8420" not in text.split("### If it doesn't start")[1].split("## By hand")[0]
