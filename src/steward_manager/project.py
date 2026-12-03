"""The compose project the manager runs Steward from, and its record of the install it made.

The project is deploy/compose.yml as shipped, byte for byte, with an override that pins Steward's image to the digest
whose signature was checked and labels the container as the manager's, and an .env that holds no secret. It lives in
the manager's own volume, at /state/steward. The record says which release and digest this manager installed; with
no record, nothing on this machine is the manager's own.

With a backup folder, the override also binds that folder at /backups, tells Steward to back up there, and says how
the person's computer names it (STEWARD_BACKUP_DIR_SHOWN), for Steward's screens. It is the only folder of the
person's computer Steward sees. Compose reads a `$` in the override as a setting to fill in, so a `$` in either is
written `$$`.

With phone access on, the override also labels compose.yml's tailscale service as the manager's, and the record turns
its profile on (`profiles`). Once the sidecar has a name on the tailnet, .env says Steward's address is there
(STEWARD_BASE_URL, an https://<name>.ts.net origin). Nothing here writes tailscale.env: the sidecar signs in with
Tailscale's own link, never an auth key.

Compose runs inside the manager, and Docker doesn't: a bind's source is a path on Docker's side, where /state and the
project folder don't exist. compose.yml's sidecar binds ./tailscale/serve.json, so with phone access on the override
gives the sidecar its volumes again without that bind (`!override`) and its serve config as a Compose config with the
file's text inline, which Compose itself puts in the container. `manager_only` finds any such path in what Compose
resolved; the manager starts no project that has one (compose.Compose.check). A named volume whose driver options
make it a bind (`type: none`, `o: bind`, `device: <path>`) asks Docker for a path the same way, and is read the same.
Once Compose has resolved a project, a relative bind and a folder of the person's at /state/... are the same text, so
the check can't let one through without the other: a person's folder there is refused when it is chosen
(hostpath.check_folder, `window`), and never recorded.

With Ask on, the record turns compose.yml's gateway profile on, and ollama-nvidia's too when Ollama runs in Docker on
an NVIDIA card; .env tells Steward where the gateway is (STEWARD_GATEWAY_URL), and only while Ask is on. With Ollama's
own app on this computer, the override gives the gateway one setting that says so and the host name that reaches the
app. Nothing here ever holds the Claude key: it goes to the gateway on an exec's standard input (gateway_exec)."""
import json
import os
import posixpath
import re
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from steward_manager.engine import DIGEST_RE, valid_path
from steward_manager.hostpath import DRIVE_ROOTS, WINDOW_STATE
from steward_manager.release import STEWARD_IMAGE, TAG_RE, version

STATE = Path(WINDOW_STATE)              # /state: the manager's own volume, inside its container
SHIPPED = Path("/app/project")          # deploy/compose.yml and deploy/tailscale/serve.json, copied in by the Dockerfile
LABEL = "app.stewardmoney.manager"
VOLUME = "steward_steward-data"         # compose.yml's steward-data volume, in the project named steward
TAILSCALE_VOLUME = "steward_tailscale-state"   # the sidecar's identity on the tailnet, kept when phone access is off
PROJECT = "steward"
RECORD = "install.json"
COPIED = ("compose.yml", "tailscale/serve.json")
BACKUPS = "/backups"                    # where Steward sees the backup folder
RESTORE_FROM = "/restore-from"          # where Steward sees a folder of another computer's backups, read-only
MAX_SHOWN = 400                         # Steward's own limit on STEWARD_BACKUP_DIR_SHOWN
# The release's other services, pinned by digest beside Steward when an update moves them.
OTHER_IMAGES = {"gateway": "ghcr.io/steward-money/steward-gateway", "proxy": "ghcr.io/steward-money/steward-proxy",
                "proxy-lan": "ghcr.io/steward-money/steward-proxy"}
ENV = """\
# Written by Steward's setup window. It holds no secret.
STEWARD_DATA_VOLUME=steward-data
STEWARD_VERSION={version}
STEWARD_SYNC_HOURS=6
STEWARD_SETUP_WINDOW=1
"""
TAILSCALE = "tailscale"                 # compose.yml's sidecar service, and the profile it is behind
SERVE_CONFIG = "steward-serve"          # the top-level config the override adds while phone access is on
SERVE_TARGET = "/config/serve.json"     # compose.yml's TS_SERVE_CONFIG
SIDECAR_VOLUMES = ("tailscale-state:/var/lib/tailscale",)   # compose.yml's sidecar volumes, without the relative bind
OVERRIDE_MARK = "@@steward-sidecar-volumes@@"   # stands where `!override` and those volumes go: JSON has no tags
MAX_SERVE = 4096                        # bytes of serve.json the override will carry
# compose.yml's pin of the sidecar's image: Docker Hub's tailscale/tailscale, a release tag and the digest pulled.
TAILSCALE_REF = re.compile(r"tailscale/tailscale:v\d+(?:\.\d+)*@(sha256:[0-9a-f]{64})")
# Steward's address on the tailnet: https, then the sidecar's MagicDNS name, <device>.<tailnet>.ts.net, and nothing else.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
TAILNET_ORIGIN = re.compile(rf"https://{_LABEL}\.{_LABEL}\.ts\.net", re.ASCII)
# Ask: compose.yml's gateway, where Steward reaches it, and Ollama in Docker on an NVIDIA card (ollama-gpu, behind the
# ollama-nvidia profile) with its one-shot pull. The models are this release's two, kept equal to the gateway's
# defaults by a test; nothing typed and nothing read from an answer is ever a model name.
GATEWAY = "gateway"
GATEWAY_URL = "http://gateway:8430"
OLLAMA_PROFILE = "ollama-nvidia"
OLLAMA_SERVICES = ("ollama-gpu", "ollama-pull")
MODELS: Mapping[str, str] = MappingProxyType({"sorting": "qwen3.5:9b-q4_K_M", "scans": "gemma4:12b-it-qat"})
# The gateway's key, its state and redaction models, and Ollama's models: kept when Ask is turned off.
GATEWAY_VOLUMES = ("steward_gateway-config", "steward_gateway-state", "steward_gateway-models", "steward_ollama-models")
# compose.yml's pin of Ollama's image (its x-ollama block): Docker Hub's ollama/ollama, a release tag and its digest.
OLLAMA_REF = re.compile(r"ollama/ollama:\d+(?:\.\d+)*@(sha256:[0-9a-f]{64})")
# The gateway's one setting for Ollama's own app, and the host name that reaches the app from the gateway's container.
OLLAMA_APP_ENV: Mapping[str, str] = MappingProxyType({"STEWARD_GATEWAY_OLLAMA": "app"})
OLLAMA_APP_HOSTS = ("host.docker.internal:host-gateway",)


@dataclass(frozen=True)
class PhoneSetting:
    address: str | None    # Steward's address on the tailnet once it has moved there; None: on its way
    turned_on_at: str


@dataclass(frozen=True)
class AskSetting:
    on: bool                                  # off keeps the key, the pairing and the models: turning on again is Undo
    ollama: Literal["docker", "app"] | None   # where a local model runs: Docker on an NVIDIA card, Ollama's own app
    turned_on_at: str


@dataclass(frozen=True)
class Install:
    release_tag: str
    steward_digest: str
    created_at: str
    verified_at: str
    backup_folder: str | None = None      # the backup folder as the person's computer names it; None: in the volume
    others: Mapping[str, str] = field(default_factory=dict)   # another release service -> its pinned digest
    phone: PhoneSetting | None = None     # phone access through the Tailscale sidecar; None: off
    ask: AskSetting | None = None         # Ask through the gateway on this computer; None: never turned on
    restore_from: str | None = None       # the restore folder as the person's computer names it; None: none bound
    # Where Docker Desktop names the Windows drives the backup folder was proved under (hostpath.DRIVE_ROOTS); None:
    # the first of them, or a computer with no such root (a Mac, Linux).
    drive_root: str | None = None


def _ask_on(ask: AskSetting | None) -> bool:
    return ask is not None and ask.on


def profiles(install: Install | None) -> tuple[str, ...]:
    """The compose profiles the install runs with: the sidecar's while phone access is on, the gateway's while Ask is
    on, and ollama-nvidia's too while a local model runs in Docker."""
    if install is None:
        return ()
    on = (TAILSCALE,) if install.phone is not None else ()
    if _ask_on(install.ask):
        on += (GATEWAY,) + ((OLLAMA_PROFILE,) if install.ask.ollama == "docker" else ())
    return on


def _lines(compose_yml: Path) -> list[str]:
    try:
        return compose_yml.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        raise ValueError("compose.yml can't be read") from None


def _pinned(lines: list[str], at: int, indent: str, ref: re.Pattern, what: str) -> str:
    """The digest in the image line, at `indent`, of the block that starts at line `at`, when `ref` matches it whole.
    ValueError when the block has no image line of its own or the image isn't pinned that way."""
    for line in lines[at + 1:]:
        if line.strip() and not line.startswith(indent[:-1]) and not line.lstrip().startswith("#"):
            break                                          # the next service, or the next top-level key
        if line.startswith(f"{indent}image:"):
            image = line.removeprefix(f"{indent}image:").strip()
            if len(image) > 1 and image[0] == image[-1] and image[0] in "\"'":
                image = image[1:-1]
            if m := ref.fullmatch(image):
                return m[1]
            break
    raise ValueError(f"compose.yml's {what} image isn't pinned by digest")


def pinned_tailscale(compose_yml: Path) -> tuple[str, str]:
    """The sidecar's image as `compose_yml` pins it, ("tailscale/tailscale", "sha256:<hex>"): the image line of its
    tailscale service. ValueError when there is no such service or its image isn't a release tag pinned by digest."""
    lines = _lines(compose_yml)
    if "services:" not in lines or f"  {TAILSCALE}:" not in lines[lines.index("services:"):]:
        raise ValueError("compose.yml has no tailscale service")
    at = lines.index(f"  {TAILSCALE}:", lines.index("services:"))
    return "tailscale/tailscale", _pinned(lines, at, "    ", TAILSCALE_REF, "tailscale")


def pinned_ollama(compose_yml: Path) -> tuple[str, str]:
    """Ollama's image as `compose_yml` pins it, ("ollama/ollama", "sha256:<hex>"): the image line of its x-ollama block,
    which ollama-gpu and ollama-pull are made from. ValueError when there is no such block or its image isn't a
    release tag pinned by digest."""
    lines = _lines(compose_yml)
    if "x-ollama: &ollama" not in lines:
        raise ValueError("compose.yml has no x-ollama block")
    return "ollama/ollama", _pinned(lines, lines.index("x-ollama: &ollama"), "  ", OLLAMA_REF, "x-ollama")


def _ask_ok(value: object) -> bool:
    return (isinstance(value, AskSetting) and type(value.on) is bool and value.ollama in (None, "docker", "app")
            and isinstance(value.turned_on_at, str))


def _phone_ok(value: object) -> bool:
    return isinstance(value, PhoneSetting) and isinstance(value.turned_on_at, str) and (
        value.address is None or (isinstance(value.address, str) and bool(TAILNET_ORIGIN.fullmatch(value.address))))


def _shown_ok(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= MAX_SHOWN
            and not any(unicodedata.category(ch) == "Cc" for ch in value))


def _others_ok(value: object) -> bool:
    return isinstance(value, Mapping) and all(
        k in OTHER_IMAGES and isinstance(v, str) and DIGEST_RE.fullmatch(v) for k, v in value.items())


def _write(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write `data` whole or not at all: a temp file beside `path`, flushed, then renamed over it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _literal(value: str) -> str:
    """`value` as compose reads it literally. Compose fills in `$NAME` and `${NAME}` in every value of the files it
    reads, so a folder named `Money $HOME` would bind another folder and one named `${` would stop compose; `$$` is a
    plain `$`. Only the override is escaped: the record and the screens keep the folder as typed."""
    return value.replace("$", "$$")


def serve_content(shipped: bytes) -> str:
    """The shipped serve.json as the text of a Compose config: UTF-8 and a JSON object of at most MAX_SERVE bytes, else
    ValueError. Compose fills in `$NAME` inside a config's content too, and tailscaled must still read
    `${TS_CERT_DOMAIN}` there, so every `$` is written `$$`."""
    if len(shipped) > MAX_SERVE:
        raise ValueError("serve.json is too long")
    try:
        text = shipped.decode("utf-8")
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError("serve.json isn't JSON") from None
    if not isinstance(value, dict):
        raise ValueError("serve.json isn't a JSON object")
    return _literal(text)


def daemon_sources(config: dict) -> list[tuple[str, str]]:
    """Every path Docker itself would be asked to read, in a project as `docker-compose config --format json` prints
    it: (service, source) for each service volume of type "bind", ("configs" | "secrets", file) for each top-level
    config or secret read from a file, and ("volumes", device) for each top-level volume whose driver options bind a
    folder (an `o` that names bind or rbind). A source that isn't text is given as ""."""
    def text(value: object) -> str:
        return value if isinstance(value, str) else ""

    def binds(opts: object) -> bool:
        o = opts.get("o") if isinstance(opts, dict) else None
        return isinstance(o, str) and bool({"bind", "rbind"} & {word.strip() for word in o.split(",")})

    found = []
    services = config.get("services") if isinstance(config, dict) else None
    for name, svc in (services.items() if isinstance(services, dict) else ()):
        volumes = svc.get("volumes") if isinstance(svc, dict) else None
        found += [(name, text(v.get("source"))) for v in (volumes if isinstance(volumes, list) else ())
                  if isinstance(v, dict) and v.get("type") == "bind"]
    for kind in ("configs", "secrets"):
        named = config.get(kind) if isinstance(config, dict) else None
        found += [(kind, text(c["file"])) for c in (named.values() if isinstance(named, dict) else ())
                  if isinstance(c, dict) and "file" in c]
    volumes = config.get("volumes") if isinstance(config, dict) else None
    found += [("volumes", text(v["driver_opts"].get("device")))
              for v in (volumes.values() if isinstance(volumes, dict) else ())
              if isinstance(v, dict) and binds(v.get("driver_opts"))]
    return found


def manager_only(config: dict, project_dir: str) -> list[tuple[str, str]]:
    """The daemon_sources Docker can't have: one that isn't an absolute path, or is `project_dir` or /state, or is
    under either. Those exist for Compose, inside the manager, and not for Docker. Paths are compared as the kernel
    reads them: any run of slashes is one, at the start too (posixpath.normpath alone keeps two leading slashes)."""
    def plain(path: str) -> str:
        return posixpath.normpath("/" + path.lstrip("/"))

    mine = (plain(project_dir), plain(str(STATE)))

    def only_here(source: str) -> bool:
        if not source.startswith("/"):
            return True
        path = plain(source)
        return any(path == m or path.startswith(m.rstrip("/") + "/") for m in mine)
    return [(where, source) for where, source in daemon_sources(config) if only_here(source)]


def _override(steward_digest: str, others: Mapping[str, str], backups: tuple[str, str] | None,
              phone: PhoneSetting | None = None, ask: AskSetting | None = None,
              restore_from: tuple[str, str] | None = None, serve: bytes | None = None) -> bytes:
    """compose.manager.yml for this digest, these other services, this backup folder, phone access and Ask; ValueError
    for any of another shape. With phone access on, the sidecar gets the manager's label, compose.yml's volumes again
    without its bind of the project's serve.json, and `serve` (that file's bytes, which must be given) as a config
    with its text inline; its image is compose.yml's own pin. With Ask on, the gateway must be pinned among `others`; with Ollama's own app it gains the
    one setting that points it there and the host name that reaches it, and with Ollama in Docker, ollama-gpu and the
    one-shot ollama-pull get the manager's label and nothing else (their image is compose.yml's own pin, and they keep
    compose.yml's networks: ollama-gpu has no way out)."""
    if not DIGEST_RE.fullmatch(steward_digest):
        raise ValueError("not an image digest")
    if not _others_ok(others):
        raise ValueError("another service is one of the release's, pinned by digest")
    if phone is not None and not _phone_ok(phone):
        raise ValueError("Steward's address on the tailnet is an https://<name>.ts.net origin")
    if ask is not None and not _ask_ok(ask):
        raise ValueError("not an Ask setting")
    if phone is not None and serve is None:
        raise ValueError("phone access needs the sidecar's serve config")
    if _ask_on(ask) and GATEWAY not in others:
        raise ValueError("Ask runs only the gateway pinned by digest")
    steward: dict = {"image": f"{STEWARD_IMAGE}@{steward_digest}", "labels": {LABEL: "1"}}
    if backups is not None:
        source, shown = backups
        if not valid_path(source) or source == "/" or not _shown_ok(shown):
            raise ValueError("the backup folder is a plain absolute path and a name to show")
        steward["volumes"] = [{"type": "bind", "source": _literal(source), "target": BACKUPS}]
        steward["environment"] = {"STEWARD_BACKUP_DIR": BACKUPS, "STEWARD_BACKUP_DIR_SHOWN": _literal(shown)}
    if restore_from is not None:
        source, shown = restore_from
        if not valid_path(source) or source == "/" or not _shown_ok(shown):
            raise ValueError("the restore folder is a plain absolute path and a name to show")
        steward["volumes"] = [*steward.get("volumes", []), {"type": "bind", "source": _literal(source),
                                                            "target": RESTORE_FROM, "read_only": True}]
        steward["environment"] = {**steward.get("environment", {}), "STEWARD_RESTORE_FROM": RESTORE_FROM,
                                  "STEWARD_RESTORE_FROM_SHOWN": _literal(shown)}
    services = {"steward": steward} | {name: {"image": f"{OTHER_IMAGES[name]}@{others[name]}", "labels": {LABEL: "1"}}
                                        for name in sorted(others)}
    document: dict = {"services": services}
    if phone is not None:
        services[TAILSCALE] = {"labels": {LABEL: "1"}, "volumes": OVERRIDE_MARK,
                               "configs": [{"source": SERVE_CONFIG, "target": SERVE_TARGET}]}
        document["configs"] = {SERVE_CONFIG: {"content": serve_content(serve)}}
    if _ask_on(ask) and ask.ollama == "app":
        services[GATEWAY] |= {"environment": dict(OLLAMA_APP_ENV), "extra_hosts": list(OLLAMA_APP_HOSTS)}
    if _ask_on(ask) and ask.ollama == "docker":
        services |= {name: {"labels": {LABEL: "1"}} for name in OLLAMA_SERVICES}
    text = json.dumps(document, indent=2) + "\n"
    if phone is not None:
        # JSON can't carry a YAML tag, so the mark stood in for the list. The quoted mark is there once, as the
        # sidecar's volumes; a name someone typed that makes a second is refused, so the tag lands nowhere else.
        quoted = json.dumps(OVERRIDE_MARK)
        if text.count(quoted) != 1:
            raise ValueError("a name is the override's own mark")
        text = text.replace(quoted, "!override " + json.dumps(list(SIDECAR_VOLUMES)))
    return text.encode()


def _folder(state: Path, into: str) -> Path:
    if into not in (PROJECT, f"{PROJECT}.next"):
        raise ValueError("the project is written to steward or steward.next")
    return state / into


def write_project(state: Path, shipped: Path, release_tag: str, steward_digest: str, *,
                  others: Mapping[str, str] = {}, backups: tuple[str, str] | None = None, into: str = PROJECT,
                  phone: PhoneSetting | None = None, ask: AskSetting | None = None,
                  restore_from: tuple[str, str] | None = None) -> Path:
    """Write Steward's compose project into `state`/`into` and return that folder. `others` pins the release's other
    services by digest; `backups` is the backup folder as (the engine's path, the person's), bound at /backups;
    `phone` labels the Tailscale sidecar as the manager's, gives it the shipped serve.json inline and, once it has
    one, puts Steward's address in .env; `ask`,
    while on, tells Steward where the gateway is and sets up where Ollama runs; `restore_from` is a folder of another
    computer's backups as (the engine's path, the person's), bound read-only at /restore-from."""
    v = version(release_tag)                       # ValueError unless it is a release tag
    copies = {rel: (shipped / rel).read_bytes() for rel in COPIED}
    override = _override(steward_digest, others, backups, phone, ask, restore_from, copies["tailscale/serve.json"])
    env = (ENV.format(version=v) + (f"STEWARD_BASE_URL={phone.address}\n" if phone and phone.address else "")
           + (f"STEWARD_GATEWAY_URL={GATEWAY_URL}\n" if _ask_on(ask) else ""))
    folder = _folder(state, into)
    for rel, data in copies.items():
        _write(folder / rel, data)
    _write(folder / "compose.manager.yml", override)
    _write(folder / ".env", env.encode(), mode=0o600)
    return folder


def write_override(state: Path, steward_digest: str, *, others: Mapping[str, str] = {},
                   backups: tuple[str, str] | None = None, into: str = PROJECT,
                   phone: PhoneSetting | None = None, ask: AskSetting | None = None,
                   restore_from: tuple[str, str] | None = None) -> Path:
    """Rewrite only the override of the project already in `state`/`into` and return that folder. compose.yml,
    serve.json and .env stay as the install's own release wrote them, so a manager from another release pairs none of
    its files with the record's digest. `phone` and `ask` are the install's, so the sidecar, the gateway and Ollama
    keep what the override gives them, and `restore_from` is the install's restore folder. With phone access on, the
    sidecar's serve config is the project's own serve.json. FileNotFoundError when there is no project there."""
    _override(steward_digest, others, backups, None, ask, restore_from)    # another shape: before the project is read
    folder = _folder(state, into)
    if not (folder / "compose.yml").is_file():
        raise FileNotFoundError("no compose project to change")
    serve = (folder / "tailscale/serve.json").read_bytes() if phone is not None else None
    override = _override(steward_digest, others, backups, phone, ask, restore_from, serve)
    _write(folder / "compose.manager.yml", override)
    return folder


def read_install(state: Path) -> Install | None:
    """The install this manager made, or None when there is no record or it can't be read. A record from before the
    backup folder, the restore folder, the other services, phone access, Ask and the drive root were kept has none
    of them. A drive root that isn't one of Docker Desktop's two is no record."""
    try:
        d = json.loads((state / RECORD).read_bytes())
    except (OSError, ValueError):
        return None
    names = [f.name for f in fields(Install)
             if f.name not in ("backup_folder", "others", "phone", "ask", "restore_from", "drive_root")]
    if not isinstance(d, dict) or not all(isinstance(d.get(n), str) for n in names):
        return None
    if not TAG_RE.fullmatch(d["release_tag"]) or not DIGEST_RE.fullmatch(d["steward_digest"]):
        return None
    folder, others = d.get("backup_folder"), d.get("others", {})
    restore = d.get("restore_from")
    if (folder is not None and not _shown_ok(folder)) or not isinstance(others, dict) or not _others_ok(others):
        return None
    if restore is not None and not _shown_ok(restore):
        return None
    drive_root = d.get("drive_root")
    if drive_root is not None and not (isinstance(drive_root, str) and drive_root in DRIVE_ROOTS):
        return None
    try:
        phone = _read_phone(d.get("phone"))
        ask = _read_ask(d.get("ask"))
    except ValueError:
        return None
    return Install(**{n: d[n] for n in names}, backup_folder=folder, others=others, phone=phone, ask=ask,
                   restore_from=restore, drive_root=drive_root)


def _read_ask(value: object) -> AskSetting | None:
    """The record's Ask setting, None when Ask was never turned on; ValueError when it can't be read."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {f.name for f in fields(AskSetting)}:
        raise ValueError("not an Ask setting")
    ask = AskSetting(on=value["on"], ollama=value["ollama"], turned_on_at=value["turned_on_at"])
    if not _ask_ok(ask):
        raise ValueError("not an Ask setting")
    return ask


def _read_phone(value: object) -> PhoneSetting | None:
    """The record's phone setting, None when it is off; ValueError when it can't be read."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {f.name for f in fields(PhoneSetting)}:
        raise ValueError("not a phone setting")
    phone = PhoneSetting(address=value["address"], turned_on_at=value["turned_on_at"])
    if not _phone_ok(phone):
        raise ValueError("not a phone setting")
    return phone


def write_install(state: Path, install: Install) -> None:
    """Record the install, atomically: a reader sees the old record or the new one, never part of one."""
    record = asdict(install) | {"others": dict(install.others)}
    _write(state / RECORD, (json.dumps(record, indent=2) + "\n").encode(), mode=0o600)
