"""The two pages a phone shows when Steward doesn't answer (web/public/offline). They say what is true, and load
nothing from elsewhere."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OFFLINE = ROOT / "web/public/offline"
DOCKER_DESKTOP = "https://www.docker.com/products/docker-desktop/"


def test_the_phones_page_no_longer_says_asleep_and_gives_both_causes():
    html = (OFFLINE / "asleep.html").read_text()
    assert "asleep" not in html and "Steward's computer isn't answering" in html
    assert html.count("Steward's computer isn't answering") == 2          # the title and the heading
    assert "It answers again when that computer is awake, its owner is signed in to it, and Steward is running." in html
    assert ("Awake for a while and still nothing? Its Tailscale sign-in may have run out. On that computer, open "
            "Steward's setup window and look at phone access.") in html
    assert "data-last-seen" in html and "This phone last reached it" in html


def test_the_computers_page_says_what_to_press_when_docker_desktop_is_open_and_steward_is_stopped():
    html = (OFFLINE / "not-running.html").read_text()
    assert "Open <a" in html and "Docker Desktop</a> and wait for it to start, then try again." in html
    assert "Still not running? In Docker Desktop, under Containers, press the play button beside steward." in html
    assert "and start Steward" not in html


def test_neither_page_loads_anything_from_elsewhere():
    for name in ("asleep.html", "not-running.html"):
        html = (OFFLINE / name).read_text()
        for url in re.findall(r'(?:src|href)="([^"]+)"', html):
            assert url.startswith("/") or url == DOCKER_DESKTOP, (name, url)
        assert re.findall(r'<a [^>]*href="(https?://[^"]+)"', html) in ([], [DOCKER_DESKTOP])
        assert "@import" not in html and "url(http" not in html
