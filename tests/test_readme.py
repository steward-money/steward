import re

from tests.public_docs import ROOT

README = ROOT / "README.md"
TAGLINE = "**Steward: secure, private, thoughtful. For you, and the people you look after.**"
PITCH = "Ask AI about your money without handing it your money."
OTHER_APPS = ("Monarch", "YNAB", "Rocket Money", "Simplifi", "Copilot Money", "Personal Finance in Claude")


def test_the_readme_opens_with_the_tagline_and_the_pitch():
    lines = README.read_text().splitlines()
    assert lines[0] == "# Steward" and TAGLINE in lines[:4] and PITCH in lines[:10]


def test_the_front_door_leads_to_the_quick_start_and_the_index():
    text = README.read_text()
    assert all(p in text for p in ("docs/quickstart/install.md", "docs/README.md"))
    assert "quickstart/demo" not in text


def test_the_readme_shows_three_or_four_screenshots():
    assert 3 <= len(re.findall(r"docs/screenshots/[\w-]+\.png", README.read_text())) <= 4


def test_the_readme_says_what_it_isnt():
    text = README.read_text().lower()
    assert "not financial or tax advice" in text and "not affiliated with anthropic" in text
    assert "agpl-3.0-or-later" in text


def test_the_readme_names_no_other_money_app():
    assert [n for n in OTHER_APPS if n.lower() in README.read_text().lower()] == []


def test_the_scope_names_arm64_and_says_mac_is_not_yet_tested():
    scope = next(l for l in README.read_text().splitlines() if l.startswith("Steward ") and "is early" in l)
    assert "arm64" in scope and "not yet tested on a Mac" in scope and "PDF" in scope


def test_no_doc_pairs_0_1_2_with_arm64_in_one_paragraph():
    """The published 0.1.2 images are amd64 only; arm64 comes with a later release."""
    from tests.public_docs import ROOT as R
    bad = []
    for path in [R / "README.md", R / "CONTRIBUTING.md", *sorted((R / "docs").rglob("*.md"))]:
        if "superpowers" in path.parts or "private" in path.parts:
            continue
        for line in path.read_text().splitlines():     # a paragraph is one line in these docs
            if "0.1.2" in line and "arm64" in line and not re.search(r"after 0\.1\.2", line):
                bad.append(f"{path.relative_to(R)}: {line.strip()[:80]}")
    assert bad == []


def test_no_doc_says_pdfs_are_read_on_arm64_as_on_x86_64_without_the_kernels_part():
    """The sandbox needs seccomp filters and Landlock from the kernel. An arm64 kernel without Landlock (some
    Raspberry Pi kernels) can't confine the reader, and PDFs wait there: "as on x86_64" alone promises too much."""
    from tests.public_docs import ROOT as R
    said, bad = 0, []
    for path in [R / "README.md", R / "CONTRIBUTING.md", *sorted((R / "docs").rglob("*.md"))]:
        if "superpowers" in path.parts or "private" in path.parts:
            continue
        for line in path.read_text().splitlines():     # a paragraph is one line in these docs
            if "as on x86_64" in line and "PDF" in line:
                said += 1
                if not re.search(r"as on x86_64,? where the kernel can confine the reader", line):
                    bad.append(f"{path.relative_to(R)}: {line.strip()[:80]}")
    assert bad == [] and said >= 2                      # the README's Scope and the install guide both say it
