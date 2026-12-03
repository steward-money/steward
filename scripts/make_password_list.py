"""Rebuild src/steward/data/common-passwords.txt, the list of common and leaked passwords Steward refuses (claim S19).

The source is SecLists' xato-net-10-million-passwords-1000000.txt (SecLists is MIT-licensed; the 10 million password
set was released into the public domain by its author), pinned below by commit and SHA-256. Any other bytes are
refused. The script opens no connection: download the file yourself into an empty folder of its own, then run this
from the repository with `python -I`:

    mkdir /tmp/seclists && cd /tmp/seclists
    curl -fLo xato.txt https://raw.githubusercontent.com/danielmiessler/SecLists/<COMMIT>/<SOURCE_PATH>
    cd - && python3 -I scripts/make_password_list.py /tmp/seclists/xato.txt

It keeps each entry whose NFKC, casefolded form has at least 12 characters (shorter ones are refused by length
anyway) and writes, one per line, sorted, deduped, ASCII, LF, the first 16 hex digits of that form's SHA-256
(steward/auth/common_passwords.py says why the list holds digests). At each release, check SecLists for a newer
commit of the file; if its bytes changed, update COMMIT and SHA256, rerun this, and commit the new list with NOTICE's
commit, count and size.
"""
import hashlib
import sys
import unicodedata
from pathlib import Path

COMMIT = "c205c36a445bff37f8e58a9ec829105cd4975c58"
SOURCE_PATH = "Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt"
SHA256 = "424a3e03a17df0a2bc2b3ca749d81b04e79d59cb7aeec8876a5a3f308d0caf51"
# steward.auth.users.MIN_PASSWORD_LEN and common_passwords.normal, digest and DIGITS, written out here so `python -I`
# needs no installed package; tests/test_password_rule.py checks that they agree.
MIN_PASSWORD_LEN = 12
DIGITS = 16
OUT = Path(__file__).resolve().parents[1] / "src" / "steward" / "data" / "common-passwords.txt"


def normal(password: str) -> str:
    return unicodedata.normalize("NFKC", password).casefold()


def digest(word: str) -> str:
    return hashlib.sha256(word.encode("utf-8", "surrogatepass")).hexdigest()[:DIGITS]


def lines(raw: bytes) -> list[str]:
    words = {normal(line.removesuffix("\r")) for line in raw.decode("utf-8").split("\n")}
    return sorted({digest(w) for w in words if len(w) >= MIN_PASSWORD_LEN})


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    raw = Path(argv[1]).read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if got != SHA256:
        print(f"Refused: the file's SHA-256 is {got}, not the pinned {SHA256} (SecLists {COMMIT[:7]}).")
        return 1
    out = lines(raw)
    data = "".join(d + "\n" for d in out).encode("ascii")
    OUT.write_bytes(data)
    print(f"Wrote {len(out):,} entries, {len(data):,} bytes, to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
