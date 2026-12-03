"""The manager's registry client: it resolves a Steward release tag on ghcr.io, anonymously, to the digest Docker pulls
and cosign checks, measures this machine's download, and lists a repository's tags for the update check.

It talks to ghcr.io only, over HTTPS, follows no redirect and reads no proxy or credential settings from the
environment. Every request says `User-Agent: steward-manager` and nothing else of ours: no version, no other header. A
tag list's next page is fetched only from the same path on ghcr.io. The digest is the sha256 of the exact bytes ghcr.io
sent for the tag, and the platform manifest's bytes must match the digest the index gives for them, so nothing here
trusts a digest ghcr.io merely states."""
import hashlib
import json
import re
from dataclasses import dataclass

import httpx2

from steward_manager.engine import DIGEST_RE

HOST = "ghcr.io"
USER_AGENT = "steward-manager"
TIMEOUT_S = 20
MAX_BYTES = 4 * 2**20      # the most a registry need accept for one manifest (OCI distribution spec)
PAGE = 1000                # tags asked for per page of a tag list
MAX_PAGES = 10
# A Link header's next page: <target>; rel="next".
NEXT_RE = re.compile(r'<([^>]*)>\s*;\s*rel="?next"?', re.ASCII)
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json",
                  "application/vnd.docker.distribution.manifest.v2+json")
# Docker's name for this machine's processor -> the platform's name in an image index.
ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}

# A repository under steward-money on ghcr.io: lowercase path parts that each start with a letter or digit, so none is
# "." or ".." and none can leave its place in the URL.
IMAGE_RE = re.compile(r"ghcr\.io/(steward-money(?:/[a-z0-9][a-z0-9._-]*)+)", re.ASCII)
# A tag, as the OCI distribution spec defines one.
IMAGE_TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", re.ASCII)
# A bearer token can only be printable ASCII with no spaces.
TOKEN_RE = re.compile(r"[\x21-\x7e]+", re.ASCII)


class RegistryError(Exception):
    """ghcr.io's answer couldn't be used: an error, a redirect, or bytes that don't match their digest."""


class Offline(RegistryError):
    """ghcr.io couldn't be reached: no network, or it didn't answer in time."""


@dataclass(frozen=True)
class Resolved:
    digest: str            # the index: what the release's signature covers and what Docker pulls
    platform_digest: str   # this machine's platform manifest within it
    size_bytes: int        # that platform's config and layers, as downloaded


def _sha(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _object(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except ValueError:
        raise RegistryError("ghcr.io's answer couldn't be read") from None
    if not isinstance(value, dict):
        raise RegistryError("ghcr.io's answer couldn't be read")
    return value


def _media_type(document: dict, headers: httpx2.Headers) -> str:
    stated = document.get("mediaType")
    if stated is not None:
        return stated if isinstance(stated, str) else ""
    return headers.get("content-type", "").split(";")[0].strip()


def _digest(body: bytes, headers: httpx2.Headers) -> str:
    """The digest of the bytes themselves; a Docker-Content-Digest header that says otherwise is refused."""
    digest = _sha(body)
    stated = headers.get("docker-content-digest")
    if stated is not None and stated != digest:
        raise RegistryError("ghcr.io's manifest doesn't match its digest")
    return digest


def _next_page(headers: httpx2.Headers, path: str) -> dict[str, str] | None:
    """The next page's `n` and `last` from a Link header, when it names `path` on ghcr.io over HTTPS and nothing else;
    else None. Only these values are used: the request goes to `path` on the client's own host."""
    m = NEXT_RE.search(headers.get("link", ""))
    if not m:
        return None
    try:
        url = httpx2.URL(f"https://{HOST}{path}").join(m[1])
    except httpx2.InvalidURL:
        return None
    items = url.params.multi_items()
    keys = [k for k, _ in items]
    if (url.scheme, url.host, url.port, url.userinfo, url.fragment, url.path) != ("https", HOST, None, b"", "", path) \
            or not set(keys) <= {"n", "last"} or len(keys) != len(set(keys)):
        return None
    return dict(items)


def _size(entry: object) -> int:
    size = entry.get("size") if isinstance(entry, dict) else None
    if type(size) is not int or size < 0:
        raise RegistryError("ghcr.io's manifest gives a size that isn't a count of bytes")
    return size


class Registry:
    def __init__(self, transport: httpx2.BaseTransport | None = None, timeout_s: float = TIMEOUT_S) -> None:
        self._http = httpx2.Client(transport=transport, base_url=f"https://{HOST}", trust_env=False,
                                   timeout=timeout_s, follow_redirects=False, headers={"User-Agent": USER_AGENT})

    def _get(self, path: str, **kw) -> tuple[bytes, httpx2.Headers]:
        try:
            with self._http.stream("GET", path, **kw) as r:
                if r.status_code != 200:
                    raise RegistryError(f"ghcr.io answered {r.status_code}")
                body = bytearray()
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise RegistryError("ghcr.io's answer was too large")
                return bytes(body), r.headers
        except (httpx2.ConnectError, httpx2.TimeoutException):
            raise Offline("ghcr.io couldn't be reached") from None
        except httpx2.TransportError:
            raise RegistryError("the connection to ghcr.io failed") from None

    def _auth(self, name: str) -> dict[str, str]:
        """An anonymous pull token for one repository, as the header that sends it."""
        body, _ = self._get("/token", params={"scope": f"repository:{name}:pull", "service": HOST})
        token = _object(body).get("token")
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            raise RegistryError("ghcr.io gave no pull token")
        return {"Authorization": f"Bearer {token}"}

    def tags(self, image: str) -> list[str]:
        """Every tag of a steward-money repository on ghcr.io, in the registry's order. Tags not in the registry's
        shape are left out. A next page is followed only to the same host and path, with only `n` and `last`, and at
        most MAX_PAGES pages are read; a Link anywhere else ends the listing."""
        m = IMAGE_RE.fullmatch(image)
        if not m:
            raise ValueError("the manager lists only a steward-money image on ghcr.io")
        path = f"/v2/{m[1]}/tags/list"
        auth = self._auth(m[1])
        found: list[str] = []
        params: dict[str, str] | None = {"n": str(PAGE)}
        pages = 0
        while params is not None and pages < MAX_PAGES:
            pages += 1
            body, headers = self._get(path, params=params, headers=auth)
            listed = _object(body).get("tags")
            if not isinstance(listed, list):
                raise RegistryError("ghcr.io's tag list couldn't be read")
            found += [t for t in listed if isinstance(t, str) and IMAGE_TAG_RE.fullmatch(t)]
            params = _next_page(headers, path)
        return found

    def resolve(self, image: str, tag: str, arch: str) -> Resolved:
        """`image:tag` on ghcr.io -> its index digest, this machine's platform manifest digest and download size.
        `arch` is Docker's own name for the machine's processor (EngineInfo.arch)."""
        m = IMAGE_RE.fullmatch(image)
        if not m or not IMAGE_TAG_RE.fullmatch(tag):
            raise ValueError("the manager resolves only a steward-money image on ghcr.io, by tag")
        name = m[1]
        platform = ARCH.get(arch)
        if platform is None:
            raise RegistryError("Steward has no image for this machine's processor")

        auth = self._auth(name)

        body, headers = self._get(f"/v2/{name}/manifests/{tag}", headers=auth | {"Accept": ", ".join(INDEX_TYPES)})
        digest = _digest(body, headers)
        index = _object(body)
        if _media_type(index, headers) not in INDEX_TYPES:
            raise RegistryError("ghcr.io's image isn't a multi-platform index")
        entries = index.get("manifests")
        if not isinstance(entries, list):
            raise RegistryError("ghcr.io's index lists no platforms")
        matches = [e for e in entries if isinstance(e, dict) and isinstance(e.get("platform"), dict)
                   and e["platform"].get("os") == "linux" and e["platform"].get("architecture") == platform]
        if len(matches) != 1:
            raise RegistryError("Steward has no image for this machine's processor")
        platform_digest = matches[0].get("digest")
        if not isinstance(platform_digest, str) or not DIGEST_RE.fullmatch(platform_digest):
            raise RegistryError("ghcr.io's index gives a digest that can't be used")

        body, headers = self._get(f"/v2/{name}/manifests/{platform_digest}",
                                  headers=auth | {"Accept": ", ".join(MANIFEST_TYPES)})
        if _digest(body, headers) != platform_digest:
            raise RegistryError("ghcr.io's manifest doesn't match its digest")
        manifest = _object(body)
        if _media_type(manifest, headers) not in MANIFEST_TYPES:
            raise RegistryError("ghcr.io's platform manifest couldn't be read")
        layers = manifest.get("layers")
        if not isinstance(layers, list):
            raise RegistryError("ghcr.io's platform manifest lists no layers")
        size = _size(manifest.get("config")) + sum(_size(layer) for layer in layers)
        return Resolved(digest=digest, platform_digest=platform_digest, size_bytes=size)
