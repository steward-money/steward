"""Compose's ${NAME} and ${NAME:-default} interpolation, for tests that read compose.yml without running Docker."""
import re
from collections.abc import Mapping

_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def interpolate(text: str, env: Mapping[str, str]) -> str:
    """${NAME} is the variable or empty; ${NAME:-default} is the default when the variable is unset or empty."""
    def sub(m: re.Match) -> str:
        value = env.get(m.group(1), "")
        return value if value or m.group(2) is None else m.group(2)
    return _REF.sub(sub, text)


def resolved(service: dict, env: Mapping[str, str]) -> dict:
    """The service with interpolate applied to every string, at any depth."""
    def walk(v):
        if isinstance(v, str):
            return interpolate(v, env)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v
    return walk(service)
