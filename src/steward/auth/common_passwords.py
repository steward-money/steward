"""Simple install spec 7.4, claim S19: the list of common and leaked passwords a new password is checked against. It
ships inside Steward (src/steward/data/common-passwords.txt, made by scripts/make_password_list.py) and is read from
disk once, so a check opens no connection: no password, or anything made from one, leaves the computer.

The file holds, one per line and sorted, the first 16 hex digits of each listed password's SHA-256, taken after NFKC
and casefold. Not the passwords themselves: a list of a million leaked passwords holds common first names and surnames,
and Steward's files are checked for the household's own names (tests/test_no_personal_strings.py, and the export's
scan of the tree and the image). It hides nothing: the source and the script are public. At 64 bits, the chance that a
password not on the list matches one of its 46,146 lines by accident is about 1 in 400 trillion."""
import hashlib
import unicodedata
from functools import lru_cache
from pathlib import Path

LIST = Path(__file__).resolve().parent.parent / "data" / "common-passwords.txt"
DIGITS = 16
MIN_PASSWORD_LEN = 12
MAX_PASSWORD_LEN = 1024     # spec 7.4: long passphrases are accepted whole (auth/users.py uses both)


def normal(password: str) -> str:
    """The form both the list and a typed password are compared in: other case and full-width letters match."""
    return unicodedata.normalize("NFKC", password).casefold()


def digest(word: str) -> str:
    """What a line of the list holds for `word` (already normal). surrogatepass: a lone surrogate can arrive in JSON."""
    return hashlib.sha256(word.encode("utf-8", "surrogatepass")).hexdigest()[:DIGITS]


@lru_cache(maxsize=1)
def _load() -> frozenset[str]:
    return frozenset(LIST.read_text(encoding="ascii").split("\n")[:-1])


def is_common(password: str) -> bool:
    """Whether `password` is on the list. One over the longest a password may be is refused by the length rule and is
    never normalised: NFKC can grow a character about 18 times, and /api/password-check is open before any account."""
    if len(password) > MAX_PASSWORD_LEN:
        return False
    return digest(normal(password)) in _load()
