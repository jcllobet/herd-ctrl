from __future__ import annotations

import re
from typing import Optional

from .errors import BoardError

TOKEN_START = re.compile(r"[A-Za-z*]")
TCHAR = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z:/]")
KEY_START = re.compile(r"[a-z*]")
KEY_CHAR = re.compile(r"[a-z0-9_\-.*]")
OTHER_ITEM = re.compile(r"^(?:-?\d{1,15}|-?\d{1,12}\.\d{1,3}|\?[01]|:[A-Za-z0-9+/=]*:)$")


def parse_profile_header(value: str) -> dict:
    """`fixer;avatar="https://example.com/fixer.png"`: an RFC 8941 Item, its name and an optional avatar string."""
    at = 0

    def fail(why: str):
        raise BoardError(400, "invalid_profile",
                         f'x-board-profile is a structured header, like fixer;avatar="https://example.com/fixer.png": {why}')

    def char(i: int) -> str:
        return value[i] if i < len(value) else ""

    def string() -> str:
        nonlocal at
        at += 1
        out = ""
        while at < len(value):
            c = value[at]
            at += 1
            if c == "\\":
                nxt = char(at)
                at += 1
                if nxt not in ('"', "\\"):
                    fail('a string escapes only " and \\')
                out += nxt
            elif c == '"':
                return out
            elif c < "\x20" or c > "\x7e":
                fail("a string is printable ASCII")
            else:
                out += c
        fail('a string is missing its closing "')

    def token() -> str:
        nonlocal at
        start = at
        while at < len(value) and TCHAR.match(value[at]):
            at += 1
        return value[start:at]

    def bare() -> tuple:
        nonlocal at
        c = char(at)
        if c == '"':
            return "string", string()
        if c and TOKEN_START.match(c):
            return "token", token()
        start = at
        while at < len(value) and value[at] not in "; ":
            at += 1
        item = value[start:at]
        if not OTHER_ITEM.match(item):
            fail("a parameter has no value after its =" if item == "" else f"{item} isn't a value")
        return "other", item

    while char(at) == " ":
        at += 1
    kind, name = bare()
    if kind == "other":
        fail("it names no profile" if name == "" else f"{name} isn't a profile's name")
    avatar: Optional[str] = None
    while char(at) == ";":
        at += 1
        while char(at) == " ":
            at += 1
        if not KEY_START.match(char(at) or "?"):
            fail("a parameter starts with a lowercase letter")
        start = at
        while at < len(value) and KEY_CHAR.match(value[at]):
            at += 1
        key = value[start:at]
        param = ("boolean", "?1")
        if char(at) == "=":
            at += 1
            param = bare()
        if key != "avatar":
            continue
        if param[0] != "string":
            fail("avatar is a string, in quotes")
        avatar = param[1]
    while char(at) == " ":
        at += 1
    if at < len(value):
        fail(f"{value[at:at + 20]!r} follows the profile")
    return {"name": name, "avatar": avatar}
