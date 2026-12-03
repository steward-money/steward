"""python3 -m tests.real_docker <scenario> [variant]: one job's scenario of the real-Docker pass."""
import sys
import traceback

from tests.real_docker.harness import Report, require_runner

SCENARIOS = ("install", "books", "upgrade", "pasted-line", "release")


def main(argv: list[str]) -> None:
    if not argv or argv[0] not in SCENARIOS or len(argv) > 2:
        sys.exit(f"usage: python3 -m tests.real_docker {{{'|'.join(SCENARIOS)}}} [variant]")
    require_runner()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")      # a Windows console's own page has no ë
    scenario, variant = argv[0], argv[1] if len(argv) == 2 else ""
    r = Report(" ".join(argv))
    try:
        if scenario == "pasted-line":
            from tests.real_docker import windows
            windows.pasted_line(r)
        elif scenario == "release":
            from tests.real_docker import release
            if variant not in ("window", "flows", "adopt"):
                sys.exit("release needs window, flows or adopt")
            release.release(r, variant)
        else:
            from tests.real_docker import stage1
            if scenario == "upgrade":
                if variant not in stage1.VARIANTS:
                    sys.exit(f"upgrade needs one of {', '.join(stage1.VARIANTS)}")
                stage1.upgrade(r, variant)
            else:
                getattr(stage1, scenario)(r)
    except Exception as e:      # noqa: BLE001 - what was checked before it is still reported
        traceback.print_exc()
        r.check("the scenario ran to its end", False, f"{type(e).__name__}: {e}"[:1500])
    r.finish()


if __name__ == "__main__":
    main(sys.argv[1:])
