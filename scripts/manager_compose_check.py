"""Run inside the manager's image on a CI runner, with the runner's Docker socket and a throwaway volume at /state:
`python /check/manager_compose_check.py`. It has the manager write Steward's compose project, then has the bundled
Compose start the Tailscale sidecar's service alone and read its serve config from inside it. That proves the project
the manager generates is one a real Docker daemon accepts, and that the sidecar sees the shipped file byte for byte.

The sidecar's image digest is fake and never pulled: the service is run with --no-deps. The project is named
steward-ci, so nothing here is named as a real install is."""
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from steward_manager.compose import COMPOSE, PATH
from steward_manager.project import SERVE_TARGET, SHIPPED, STATE, PhoneSetting, write_project

FAKE_DIGEST = "sha256:" + "0" * 64
CI_PROJECT = "steward-ci"
ENV = {"PATH": PATH, "HOME": "/tmp", "DOCKER_HOST": "unix:///var/run/docker.sock"}


def argv(project: Path, *verb: str) -> list[str]:
    return [COMPOSE, "--project-name", CI_PROJECT, "--project-directory", str(project), "-f", "compose.yml",
            "-f", "compose.manager.yml", "--profile", "tailscale", *verb]


def main() -> int:
    phone = PhoneSetting(None, datetime.now(timezone.utc).isoformat())
    project = write_project(STATE, SHIPPED, "v0.0.0", FAKE_DIGEST, phone=phone)
    try:
        done = subprocess.run(argv(project, "run", "--rm", "--no-deps", "-T", "--entrypoint", "cat", "tailscale",
                                   SERVE_TARGET), env=ENV, cwd=project, capture_output=True)
        want = (SHIPPED / "tailscale" / "serve.json").read_bytes()
        if done.returncode == 0 and done.stdout == want:
            return 0
        print(f"the sidecar's serve config is {len(done.stdout)} bytes, the shipped one {len(want)} "
              f"(exit {done.returncode})")
        return 1
    finally:
        subprocess.run(argv(project, "down"), env=ENV, cwd=project, capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
