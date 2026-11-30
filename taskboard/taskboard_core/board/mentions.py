from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Set

FENCED_CODE = re.compile(r"```[\s\S]*?```")
INLINE_CODE = re.compile(r"`[^`\n]*`")
NAME = r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?"
HANDLE = re.compile(rf"(?<![\w@.-])@({NAME}(?:/{NAME})?)(?!:\S|[a-z0-9_/-]|\.(?=[a-z0-9]))", re.IGNORECASE)
EXACT = re.compile(r"(?<![\w@.-])@\[([^\]\s]+)\]")


def prose_only(text: str) -> str:
    """The text with code blanked out, at the same length, so mentions in code are never found."""
    blank = lambda match: " " * len(match.group(0))
    return INLINE_CODE.sub(blank, FENCED_CODE.sub(blank, text))


def found(text: str) -> List[tuple]:
    """Each mention in prose as (index, length, kind, name): `actor` for `@[id]`, `handle` for `@ada`."""
    prose = prose_only(text)
    out = [(m.start(), len(m.group(0)), "actor", m.group(1)) for m in EXACT.finditer(prose)]
    rest = EXACT.sub(lambda m: " " * len(m.group(0)), prose)
    out += [(m.start(), len(m.group(0)), "handle", m.group(1).lower()) for m in HANDLE.finditer(rest)]
    return sorted(out)


def term(name: str) -> str:
    return name if ":" in name else name.lower()


def terms(text: str) -> Set[str]:
    return {term(name) for _, _, _, name in found(text)}


def resolve(text: str, holder: Callable[[str], Optional[str]]) -> str:
    """Store a handle exactly one actor has as `@[actor-id]`; keep any other mention as typed."""
    out, at = "", 0
    for index, length, kind, name in found(text):
        written = text[index:index + length]
        actor = holder(name) if kind == "handle" else None
        out += text[at:index] + (f"@[{actor}]" if actor else written)
        at = index + length
    return out + text[at:]


def holders(actors: Dict[str, dict]) -> Callable[[str], Optional[str]]:
    by_handle: Dict[str, List[str]] = {}
    for actor in actors.values():
        by_handle.setdefault(actor["handle"].lower(), []).append(actor["id"])
    return lambda handle: by_handle[handle][0] if len(by_handle.get(handle, [])) == 1 else None
