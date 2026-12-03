"""The compose runner: docker-compose, copied into the manager's image by digest, run on the generated project in the
manager's own volume. It never removes a volume or an image (no `-v`, `--volumes` or `--rmi`), never builds, and never
pulls: the image is already pulled by digest and checked before `up`.

The install record turns profiles on (`project.profiles`: the Tailscale sidecar's while phone access is on, the
gateway's and Ollama's while Ask is). They are read each time compose runs, so the record as it is then is the one
that counts.

Compose runs here, inside the manager, and Docker doesn't: a bind whose source is in the project folder or under
/state names nothing Docker can see, and Docker makes an empty folder there instead. So `up` and `run_pull` read the
project first, as Compose resolves it for the services they will start, and start nothing when it asks for such a
path (`check`)."""
import json
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal

from steward_manager.project import MODELS, manager_only

COMPOSE = "/usr/local/bin/docker-compose"
PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
TIMEOUT_S = 600
# A service stopped on its own -> the profile it sits behind in compose.yml.
ALONE = {"tailscale": "tailscale", "gateway": "gateway", "ollama-gpu": "ollama-nvidia"}
PULL = "ollama-pull"                    # compose.yml's one-shot model pull, and the profile it is behind
MANAGER_ONLY = "The project asks Docker for a folder only Steward's setup window can see."


class ComposeError(Exception):
    """docker-compose failed. `output` is what it printed, kept for the screen and never logged, so it stays out of
    the exception's own message."""

    def __init__(self, output: str) -> None:
        super().__init__("docker-compose failed")
        self.output = output


def _text(value: str | bytes | None) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


class Compose:
    def __init__(self, project_dir: Path, run=subprocess.run,
                 profiles: Callable[[], tuple[str, ...]] = tuple) -> None:
        self._dir = project_dir
        self._run = run
        self._profiles = profiles

    def _compose(self, *verb: str, profiles: Iterable[str] = ()) -> str:
        record = tuple(self._profiles())
        named = list(profiles)
        if named and "*" not in named:
            # Compose reads COMPOSE_PROFILES only when no --profile is given, so the record's are named beside these.
            named += [p for p in record if p not in named]
        argv = [COMPOSE, "--project-name", "steward", "--project-directory", str(self._dir),
                "-f", "compose.yml", "-f", "compose.manager.yml",
                *(arg for p in named for arg in ("--profile", p)), *verb]
        env = {"PATH": PATH, "HOME": "/tmp", "DOCKER_HOST": "unix:///var/run/docker.sock"}
        if record:
            env["COMPOSE_PROFILES"] = ",".join(record)
        try:
            # cwd too: compose reads -f paths from the working folder, not the project directory.
            done = self._run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_S,
                             cwd=self._dir, env=env)
        except subprocess.TimeoutExpired as e:
            raise ComposeError(_text(e.stdout) + _text(e.stderr) + "\ndocker-compose didn't finish in 10 minutes.") \
                from None
        except OSError as e:
            raise ComposeError(f"docker-compose couldn't run: {e.strerror or e}") from None
        if done.returncode != 0:
            raise ComposeError(_text(done.stdout) + _text(done.stderr))
        return _text(done.stdout)

    def up(self, profiles: Iterable[str] = ()) -> None:
        """Start the project. A service behind a profile (the gateway, a proxy) is started only when its profile is
        named here or the install record turns it on: the project's .env turns none on. Nothing starts when the
        project asks Docker for a path only the manager has (`check`)."""
        profiles = tuple(profiles)
        self.check(profiles)
        self._compose("up", "-d", "--pull", "never", "--no-build", profiles=profiles)

    def stop(self, profiles: Iterable[str] = ()) -> None:
        self._compose("stop", profiles=profiles)

    def stop_service(self, name: Literal["tailscale", "gateway", "ollama-gpu"]) -> None:
        """Stop the Tailscale sidecar, the gateway or Ollama on its card alone, naming the profile it sits behind. Its
        container and its volumes stay: no `rm`, no `-v`."""
        if name not in ALONE:
            raise ValueError("only the Tailscale sidecar, the gateway and Ollama are stopped on their own")
        self._compose("stop", name, profiles=(ALONE[name],))

    def run_pull(self, model: str) -> None:
        """Start compose.yml's one-shot ollama-pull for one of this release's models, detached and with no terminal;
        it removes itself when the pull ends. It pulls no image (--pull never): the manager pulls the pinned Ollama
        image by digest first, as for `up`. Its progress is read from its log."""
        if not isinstance(model, str) or model not in MODELS.values():
            raise ValueError("only a model this release names is pulled")
        self.check((PULL,))
        self._compose("run", "-d", "-T", "--rm", "--pull", "never", PULL, model, profiles=(PULL,))

    def down(self) -> None:
        self._compose("down")

    def config(self) -> dict:
        """The project as compose reads it, with every profile on, so a service behind a profile is checked too. Its
        output holds the settings from .env, so it is never logged; one that isn't a JSON object is a ComposeError."""
        return self._config(("*",))

    def resolved(self, profiles: Iterable[str] = ()) -> dict:
        """The project as compose reads it for the services that will run: those behind no profile, and those behind
        a profile the install record turns on or `profiles` names, as `up` with the same profiles would start. Never
        logged, as `config`."""
        return self._config(profiles)

    def check(self, profiles: Iterable[str] = ()) -> None:
        """ComposeError(MANAGER_ONLY) when the services that will run ask Docker for a path only the manager has: a
        bind from the project folder or /state, or a config or secret read from a file there. The path is in neither
        the error nor a log."""
        if manager_only(self.resolved(profiles), str(self._dir)):
            raise ComposeError(MANAGER_ONLY)

    def _config(self, profiles: Iterable[str]) -> dict:
        out = self._compose("config", "--format", "json", profiles=profiles)
        try:
            config = json.loads(out)
        except ValueError:
            raise ComposeError(out) from None
        if not isinstance(config, dict):
            raise ComposeError(out)
        return config

    def ps(self) -> list[dict]:
        """Every service's container, stopped ones included. Compose prints a JSON array or, in newer releases, one
        object a line; both are read."""
        out = self._compose("ps", "--all", "--format", "json").strip()
        try:
            rows = json.loads(out) if out.startswith("[") else [json.loads(line) for line in out.splitlines()
                                                                if line.strip()]
        except ValueError:
            raise ComposeError(out) from None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ComposeError(out)
        return rows
