"""The real-Docker pass (.github/workflows/real-docker.yml): Steward's own flows on a real Docker daemon, on GitHub's
runners and nowhere else. `python3 -m tests.real_docker <scenario>` drives plain docker, docker compose and Steward's
own CLI, and checks what it sees exactly. Standard library only, so the Linux jobs need nothing installed.

It is not collected by pytest (no test_ module here) and refuses to start off a runner (harness.require_runner): the
desk it is written on runs a live Steward and never runs Docker for a test. tests/test_real_docker_driver.py checks
the parts that touch nothing."""
