"""What every scenario shares: running commands, the list of checks, Steward over HTTP, and compose in a folder."""
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from tests.perf.stopwatch import Stopwatch
from tests.waiting import wait_until

ROOT = Path(__file__).resolve().parents[2]
SRC_TAG = "src"                                   # the images built from this checkout: ghcr.io/steward-money/<name>:src
REPO = "ghcr.io/steward-money"
OLD = "0.1.2"                                     # the published, signed release an upgrade starts from
OLD_COMMIT = "c26024b9"                           # 0.1.2's commit here (tests/fixtures/upgrade_0_1_2/make_data.py)
SETUP_TOKEN = re.compile(r"/setup#([A-Za-z0-9_-]{20,})")
CSV_HEAD = "Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"


def require_runner(env=os.environ) -> None:
    """Stop unless this is a GitHub runner. The scenarios build images, start containers and bind ports."""
    if env.get("GITHUB_ACTIONS") != "true" or not env.get("RUNNER_TEMP"):
        sys.exit("tests.real_docker runs only on a GitHub runner (.github/workflows/real-docker.yml), never on a desk.")


@dataclass
class Ran:
    code: int
    out: str
    err: str


def sh(*args: str, check: bool = True, input: str | bytes | None = None, env: dict | None = None,
       cwd: Path | str | None = None, timeout: float = 900, show: bool = True) -> Ran:
    """Run one command, printing it first. The arguments are printed as given, so nothing secret is ever one."""
    if show:
        print("$ " + " ".join(args), flush=True)
    data = input.encode() if isinstance(input, str) else input
    p = subprocess.run(list(args), input=data, capture_output=True, cwd=cwd, timeout=timeout,
                       env={**os.environ, **env} if env else None)
    r = Ran(p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"))
    if check and r.code != 0:
        raise RuntimeError(f"{' '.join(args)} exited {r.code}\n--- stdout\n{r.out[-4000:]}\n--- stderr\n{r.err[-4000:]}")
    return r


@dataclass
class Report:
    """Every check a scenario makes, in order. A check that fails is written down and the scenario goes on where it
    can, so one run says everything; finish() exits 1 when any failed."""
    scenario: str
    rows: list[tuple[str, str, str]] = field(default_factory=list)     # (PASS | FAIL | SKIP | TIME | NOTE, name, detail)

    def _add(self, kind: str, name: str, detail: str) -> None:
        self.rows.append((kind, name, detail))
        print(f"{kind:4} {name}" + (f": {detail}" if detail else ""), flush=True)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self._add("PASS" if ok else "FAIL", name, detail)
        return bool(ok)

    def equal(self, name: str, got, want) -> bool:
        return self.check(name, got == want, "" if got == want else f"got {got!r}, expected {want!r}")

    def skip(self, name: str, reason: str) -> None:
        self._add("SKIP", name, reason)

    def note(self, name: str, detail: str) -> None:
        self._add("NOTE", name, detail)

    def timed(self, name: str, seconds: float) -> None:
        self._add("TIME", name, f"{seconds:.1f} s")

    @property
    def failed(self) -> list[str]:
        return [name for kind, name, _ in self.rows if kind == "FAIL"]

    def markdown(self) -> str:
        lines = [f"### {self.scenario}", "", "| | Check | |", "|---|---|---|"]
        lines += [f"| {kind} | {name} | {detail.replace('|', '/').replace(chr(10), ' ')[:300]} |"
                  for kind, name, detail in self.rows]
        return "\n".join(lines) + "\n"

    def finish(self) -> None:
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(self.markdown() + "\n")
        print(f"\n{self.scenario}: {sum(k == 'PASS' for k, _, _ in self.rows)} passed, {len(self.failed)} failed, "
              f"{sum(k == 'SKIP' for k, _, _ in self.rows)} skipped", flush=True)
        if self.failed:
            sys.exit("FAILED: " + "; ".join(self.failed))


class Http:
    """One browser's worth of requests: a cookie jar, JSON in and out, and the status with every answer. It sends no
    Origin and no Sec-Fetch-Site unless given, as a program does (steward/api/origin.py lets that through). Like a
    browser, it sends a Secure cookie back to http://localhost, which browsers hold to be as good as https; Steward's
    cookies are always Secure (steward/auth/cookies.py)."""

    def __init__(self, base: str, *, cafile: str | None = None, headers: dict[str, str] | None = None) -> None:
        self.base = base.rstrip("/")
        self.headers = dict(headers or {})
        loopback = urllib.parse.urlsplit(self.base).hostname in ("localhost", "127.0.0.1")
        self.jar = http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(
            secure_protocols=("https", "wss", "http") if loopback else ("https", "wss")))
        handlers: list = [urllib.request.HTTPCookieProcessor(self.jar)]
        if cafile is not None:               # Caddy's own certificate authority, read from its volume and trusted here
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=cafile)))
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, method: str, path: str, body=None, *, raw: bytes | None = None, headers: dict | None = None,
             timeout: float = 60) -> tuple[int, object]:
        data, h = raw, {**self.headers, **(headers or {})}
        if body is not None:
            data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                status, text = r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode("utf-8", "replace")
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def get(self, path: str, **kw):
        return self.call("GET", path, **kw)

    def post(self, path: str, body=None, **kw):
        return self.call("POST", path, {} if body is None and "raw" not in kw else body, **kw)


def wait_for(what: str, probe, *, timeout: float = 180, every: float = 1.0):
    """probe() until it returns something true, and that is returned; RuntimeError naming `what` after `timeout`
    seconds. A probe that raises isn't up yet. The waiting is wait_until()'s (tests/waiting.py)."""
    seen: dict = {"got": None, "last": None}

    def looked() -> bool:
        try:
            seen["got"] = probe()
        except Exception as e:      # noqa: BLE001 - not up yet
            seen["got"], seen["last"] = None, e
        return bool(seen["got"])
    try:
        wait_until(looked, what, timeout, every)
    except AssertionError:
        last = seen["last"]
        raise RuntimeError(f"{what}: not within {timeout:.0f} s" + (f" (last: {last!r})" if last else "")) from None
    return seen["got"]


def happens(what: str, probe, *, timeout: float, every: float = 1.0) -> bool:
    """wait_for() for a check: False, with the reason printed, when it never came true."""
    try:
        wait_for(what, probe, timeout=timeout, every=every)
    except RuntimeError as e:
        print(e, flush=True)
        return False
    return True


def speaks_tls(address: str) -> bool:
    """True once a server at this https address answers a TLS hello in TLS: with a certificate, or with an alert
    because it has none for the name yet. A closed port is False, and so is Docker's own forwarder with nothing behind
    it, which takes the connection and drops it."""
    try:
        urllib.request.urlopen(address, timeout=5).close()
    except urllib.error.HTTPError:
        return True
    except urllib.error.URLError as e:
        return isinstance(e.reason, ssl.SSLError) and not isinstance(e.reason, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
    except OSError:
        return False
    return True


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def csv_rows(tag: str, rows: list[tuple[str, str, str]]) -> str:
    """A card export Steward reads without being told its layout: (MM/DD/YYYY, description, amount) rows."""
    return CSV_HEAD + "".join(f"{day},{day},{what} {tag},Shopping,Sale,{amount},\n" for day, what, amount in rows)


def snapshot(books: list[dict], accounts: dict[str, list[dict]], transactions: dict[str, list[dict]]) -> dict:
    """The books and their rows, cut to what must be the same before and after: no label, date of asking or field a
    newer Steward added."""
    return {
        "books": sorted((b["slug"], b["name"], b["kind"], b["role"]) for b in books),
        "accounts": {slug: sorted((a["id"], a["name"], a["type"], a["owner"], a["balance_cents"]) for a in rows)
                     for slug, rows in sorted(accounts.items())},
        "transactions": {slug: sorted((t["id"], t["posted_at"], t["amount_cents"], t["raw_description"]) for t in rows)
                         for slug, rows in sorted(transactions.items())},
    }


def counts(snap: dict) -> str:
    return (f"{len(snap['books'])} book(s), {sum(map(len, snap['accounts'].values()))} account(s), "
            f"{sum(map(len, snap['transactions'].values()))} row(s)")


def holding(secret: str, texts: dict[str, str]) -> list[str]:
    """The names of the texts that hold `secret`, or any run of eight characters of it when it is 16 or longer (a
    key cut short in a log line is still a key)."""
    if not secret:
        raise ValueError("no secret to look for")
    parts = {secret} if len(secret) < 16 else {secret[i:i + 8] for i in range(len(secret) - 7)}
    return sorted(name for name, text in texts.items() if any(p in text for p in parts))


class Steward:
    """Steward at one address, as a signed-in browser."""

    def __init__(self, base: str = "http://localhost:8420", *, cafile: str | None = None) -> None:
        self.http = Http(base, cafile=cafile)

    def health(self) -> dict | None:
        status, body = self.http.get("/api/health", timeout=5)
        return body if status == 200 and isinstance(body, dict) and body.get("ok") else None

    def wait(self, timeout: float = 180) -> dict:
        return wait_for(f"Steward at {self.http.base}", self.health, timeout=timeout)

    def make_first(self, token: str, username: str, password: str, name: str = "Alex",
                   email: str | None = None) -> tuple[int, object]:
        """The first account, with the requests the setup page makes. 0.1.2 asked for an email address; since then
        it is optional, and left out here unless given."""
        status, body = self.http.post("/api/setup/check", {"token": token})
        if status != 200:
            return status, body
        form = {"token": token, "display_name": name, "username": username, "password": password,
                "device_label": "real-docker pass"}
        return self.http.post("/api/setup", form | ({"email": email} if email else {}))

    def login(self, username: str, password: str) -> int:
        self.http.jar.clear()
        return self.http.post("/api/auth/login", {"username": username, "password": password})[0]

    def me(self) -> int:
        return self.http.get("/api/auth/me")[0]

    def add_account(self, slug: str, name: str, kind: str, balance_cents: int) -> int:
        status, body = self.http.post(f"/api/b/{slug}/accounts", {"name": name, "type": kind, "owner": "joint",
                                                                  "balance_cents": balance_cents})
        if status != 201:
            raise RuntimeError(f"making an account answered {status}: {body}")
        return body["id"]

    def import_csv(self, slug: str, account_id: int, name: str, text: str) -> int:
        """The web's own three requests (web/e2e/fixtures.ts importFile): stage, preview, commit. The rows imported."""
        status, staged = self.http.call("POST", f"/api/b/{slug}/import/files", raw=text.encode(),
                                        headers={"Content-Type": "text/csv", "X-Filename": name})
        if status != 201 or not staged["files"] or "token" not in staged["files"][0]:
            raise RuntimeError(f"staging {name} answered {status}: {staged}")
        req = {"batch": staged["batch"], "simplefin_include": [],
               "files": [{"token": f["token"], "account_id": account_id, "layout": None, "include": []}
                         for f in staged["files"]]}
        status, preview = self.http.post(f"/api/b/{slug}/import/batch/preview", req)
        if status != 200:
            raise RuntimeError(f"the preview of {name} answered {status}: {preview}")
        status, done = self.http.post(f"/api/b/{slug}/import/batch/commit", {**req, "digest": preview["digest"]})
        if status != 201:
            raise RuntimeError(f"the commit of {name} answered {status}: {done}")
        return done["imported"]

    def snapshot(self) -> dict:
        status, body = self.http.get("/api/books")
        if status != 200:
            raise RuntimeError(f"/api/books answered {status}: {body}")
        accounts, transactions = {}, {}
        for b in body["books"]:
            slug = b["slug"]
            status, got = self.http.get(f"/api/b/{slug}/accounts")
            if status != 200:
                raise RuntimeError(f"{slug}'s accounts answered {status}: {got}")
            accounts[slug] = got["accounts"]
            status, got = self.http.get(f"/api/b/{slug}/transactions?limit=500")
            if status != 200:
                raise RuntimeError(f"{slug}'s rows answered {status}: {got}")
            transactions[slug] = got["transactions"]
        return snapshot(body["books"], accounts, transactions)


def recent_days(today: str | None = None) -> tuple[str, str, str]:
    """Three days just past, as a card export writes them. `today` is YYYY-MM-DD; left out, it is the Docker daemon's
    date, which is the date Steward's container has."""
    noon = time.mktime(time.strptime((today or docker_now())[:10] + " 12", "%Y-%m-%d %H"))
    return tuple(time.strftime("%m/%d/%Y", time.localtime(noon - d * 86400)) for d in (6, 4, 2))


def seed(s: Steward, tag: str = "ONE") -> int:
    """Two accounts and three rows in Ours, through the same requests the web makes. The card account's id."""
    a, b, c = recent_days()
    s.add_account("ours", "Checking", "checking", 123456)
    card = s.add_account("ours", "Everyday card", "credit", 0)
    more(s, card, tag, [(a, "HARBOR GROCERY", "-64.18"), (b, "CITY PARKING", "-12.00"), (c, "CORNER CAFE", "-4.50")])
    return card


def more(s: Steward, card: int, tag: str, rows: list[tuple[str, str, str]] | None = None) -> None:
    """More rows on the card, told apart by `tag`."""
    rows = rows or [(recent_days()[2], "BOOK SHOP", "-21.00"), (recent_days()[1], "BAKERY", "-7.25")]
    n = s.import_csv("ours", card, f"card-{tag.lower()}.csv", csv_rows(tag, rows))
    if n != len(rows):
        raise RuntimeError(f"the import brought in {n} rows, not {len(rows)}")


class Compose:
    """docker compose in one folder, as a person types it there."""

    def __init__(self, folder: Path, env: dict[str, str] | None = None) -> None:
        self.folder, self.env = folder, env or {}

    def __call__(self, *args: str, check: bool = True, input: str | bytes | None = None, timeout: float = 900) -> Ran:
        return sh("docker", "compose", *args, cwd=self.folder, env=self.env, check=check, input=input, timeout=timeout)

    def steward(self, *args: str, check: bool = True, input: str | bytes | None = None) -> Ran:
        """`docker compose exec -T steward steward <args>`."""
        return self("exec", "-T", "steward", "steward", *args, check=check, input=input)

    def setup_token(self, *, before_up: bool = False) -> str:
        """The token of the one-time link `steward setup` prints. `before_up`: as 0.1.2's quick start had it, in a
        container of its own before the first `up`, where it also made the key and the books."""
        said = self("run", "--rm", "-T", "steward", "steward", "setup") if before_up else self.steward("setup")
        m = SETUP_TOKEN.search(said.out)
        if not m:
            raise RuntimeError("steward setup printed no link")
        return m[1]

    def container(self, service: str = "steward") -> str:
        got = self("ps", "-a", "-q", "--no-trunc", service).out.split()
        if len(got) != 1:
            raise RuntimeError(f"{len(got)} containers for {service}, expected 1")
        return got[0]

    def logs(self, *services: str) -> str:
        r = self("logs", "--no-color", *services, check=False)
        return r.out + r.err


def inspect(ref: str, fmt: str) -> str:
    return sh("docker", "inspect", "--format", fmt, ref, show=False).out.strip()


BUILDS = {"steward": (".", "Dockerfile"), "steward-proxy": ("deploy/proxy", "deploy/proxy/Dockerfile"),
          "steward-gateway": (".", "deploy/gateway/Dockerfile"), "steward-manager": (".", "deploy/manager/Dockerfile")}


def build(name: str, *, args: dict[str, str] | None = None) -> float:
    """Build one of Steward's images from this checkout as ghcr.io/steward-money/<name>:src. The seconds it took."""
    context, file = BUILDS[name]
    extra = [x for k, v in (args or {}).items() for x in ("--build-arg", f"{k}={v}")]
    took = Stopwatch()
    sh("docker", "build", "--quiet", "-t", f"{REPO}/{name}:{SRC_TAG}", "-f", file, *extra, context, cwd=ROOT,
       timeout=1500)
    return took.seconds()


def root_read(path: str) -> bytes:
    """A file only Steward's user or root may read (the key, a volume's files), read as root on the runner."""
    return subprocess.run(["sudo", "cat", path], capture_output=True, check=True).stdout


def root_list(path: str) -> list[str]:
    """Every file under a folder, as root, relative to it and sorted; [] when the folder isn't there."""
    p = subprocess.run(["sudo", "find", path, "-mindepth", "1", "-type", "f", "-printf", "%P\n"], capture_output=True)
    return sorted(p.stdout.decode().split("\n")[:-1]) if p.returncode == 0 else []


def volume_path(name: str) -> str | None:
    r = sh("docker", "volume", "inspect", "--format", "{{.Mountpoint}}", name, check=False, show=False)
    return r.out.strip() if r.code == 0 else None


DAEMON_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", re.ASCII)


def docker_now() -> str:
    """The Docker daemon's own clock, as it stamps its events (2026-11-30T07:26:49.123456789Z). A mark taken before a
    step is where docker events, docker logs and the daemon's log are read from after it, so the driver's clock is
    never set against the daemon's."""
    got = sh("docker", "info", "--format", "{{.SystemTime}}", show=False).out.strip()
    if not DAEMON_TIME.fullmatch(got):
        raise RuntimeError(f"docker info gave its time as {got!r}, not as a UTC timestamp")
    return got


def events(since: str, *filters: str) -> str:
    """Docker's own record of what it was asked since that mark: one line an event, an exec's command line among
    them."""
    args = [x for f in filters for x in ("--filter", f)]
    return sh("docker", "events", "--since", since, "--until", docker_now(), *args, show=False).out


def daemon_log(since: str) -> str:
    """The Docker daemon's own log since that mark, from the journal (which takes the second, not its fraction)."""
    return sh("sudo", "journalctl", "-u", "docker", "--since", f"{since[:10]} {since[11:19]} UTC", "--no-pager",
              show=False, check=False).out


def runner_facts(r: Report) -> None:
    """Which Docker this run met: the engine, Compose and the kernel, for the report."""
    engine = sh("docker", "version", "--format", "{{.Server.Version}}", show=False).out.strip()
    compose = sh("docker", "compose", "version", "--short", show=False).out.strip()
    r.note("Docker on this runner", f"Engine {engine}, Compose {compose}, kernel {os.uname().release}, "
           f"storage {sh('docker', 'info', '--format', '{{.Driver}}', show=False).out.strip()}")


def diagnostics(*composes: Compose) -> None:
    """What a failed scenario leaves for the log: every container, and each project's last lines."""
    print("\n--- diagnostics", flush=True)
    print(sh("docker", "ps", "-a", "--no-trunc", check=False).out)
    for c in composes:
        print(c("logs", "--no-color", "--tail", "80", check=False).out[-12000:])
