from __future__ import annotations

from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple, Union

from .errors import BoardError, forbidden
from .rules import CHANNEL, CHANNEL_PATH_MAX

PERMISSIONS = ("read", "post", "react", "label", "sync", "manage")
ORDER = {name: index for index, name in enumerate(PERMISSIONS)}
IMPLIES = {"read": (), "post": (), "react": ("read",), "label": ("read",), "sync": ("read",),
           "manage": ("read", "post", "react", "label", "sync")}
CAN_MAX = 4000
SHAPE = "write *, a channel, or a channel and its subtree (feedback/)"

Grant = Union[str, Iterable[str]]
Pattern = Tuple[str, str]


def invalid_can(message: str) -> BoardError:
    return BoardError(400, "invalid_can", message)


def parse_pattern(pattern: str) -> Pattern:
    """`*` is every channel, `dev` one channel, and `dev/` that channel and its subtree."""
    if pattern == "*":
        return ("all", "")
    if "*" in pattern:
        before = pattern[:pattern.index("*")].rstrip("/")
        hint = ("write * for every channel" if not before else
                f"write {before}/ for {before} and its subtree" if CHANNEL.match(before) else SHAPE)
        raise invalid_can(f"invalid channel pattern {pattern}: {hint}")
    subtree = pattern.endswith("/")
    path = pattern[:-1] if subtree else pattern
    if not path or len(path) > CHANNEL_PATH_MAX or not CHANNEL.match(path):
        raise invalid_can(f"invalid channel pattern {pattern or '(empty)'}: {SHAPE}")
    return ("subtree" if subtree else "exact", path)


def key_of(pattern: Pattern) -> str:
    kind, path = pattern
    return "*" if kind == "all" else f"{path}/" if kind == "subtree" else path


def expand(grant: Grant) -> FrozenSet[str]:
    """A grant with what it implies: `label` is also `read`, `manage` is everything."""
    out = set()

    def add(permission: str) -> None:
        if permission not in ORDER:
            raise invalid_can(f"unknown permission {permission}: use {', '.join(PERMISSIONS)}")
        if permission in out:
            return
        out.add(permission)
        for implied in IMPLIES[permission]:
            add(implied)

    for permission in (PERMISSIONS if grant == "all" else grant):
        add(permission)
    return frozenset(out)


def under(channel: str, path: str) -> bool:
    return channel == path or channel.startswith(path + "/")


class Access:
    """What a caller may do in each channel. An exact channel beats the longest subtree, which beats `*`."""

    def __init__(self, entries: Iterable[Tuple[Pattern, FrozenSet[str]]]):
        self.all: Optional[FrozenSet[str]] = None
        self.exact: Dict[str, FrozenSet[str]] = {}
        subtrees: List[Tuple[str, FrozenSet[str]]] = []
        for (kind, path), permissions in entries:
            if kind == "all":
                self.all = permissions
            elif kind == "exact":
                self.exact[path] = permissions
            else:
                subtrees.append((path, permissions))
        self.subtrees = sorted(subtrees, key=lambda item: -len(item[0]))

    @classmethod
    def of(cls, can) -> "Access":
        if can == "all" or isinstance(can, (list, tuple)):
            return cls([(("all", ""), expand(can))]).canonical()
        return cls([(parse_pattern(p), expand(g)) for p, g in can.items()]).canonical()

    def entries(self) -> List[Tuple[Pattern, FrozenSet[str]]]:
        out: List[Tuple[Pattern, FrozenSet[str]]] = []
        if self.all is not None:
            out.append((("all", ""), self.all))
        out += [(("subtree", p), s) for p, s in self.subtrees]
        out += [(("exact", p), s) for p, s in self.exact.items()]
        return out

    def resolve(self, channel: str, subtree_only: bool = False) -> FrozenSet[str]:
        if not subtree_only and channel in self.exact:
            return self.exact[channel]
        for path, permissions in self.subtrees:
            if under(channel, path):
                return permissions
        return self.all or frozenset()

    def at_pattern(self, pattern: Pattern) -> FrozenSet[str]:
        kind, path = pattern
        if kind == "all":
            return self.all or frozenset()
        return self.resolve(path, subtree_only=kind == "subtree")

    def parent(self, pattern: Pattern) -> FrozenSet[str]:
        kind, path = pattern
        if kind == "exact":
            return self.resolve(path, subtree_only=True)
        if kind == "subtree":
            for other, permissions in self.subtrees:
                if other != path and under(path, other):
                    return permissions
        return self.all or frozenset()

    def canonical(self) -> "Access":
        kept = [(pattern, permissions) for pattern, permissions in self.entries()
                if (permissions if pattern[0] == "all" else permissions != self.parent(pattern))]
        return Access(kept)

    def can(self, permission: str, channel: str) -> bool:
        return permission in self.resolve(channel)

    def readable(self, channel: str) -> bool:
        return self.can("read", channel)

    def everywhere(self, permission: str) -> bool:
        return permission in (self.all or ()) and all(permission in p for _, p in self.entries())

    def anywhere(self, permission: str) -> bool:
        return any(permission in p for _, p in self.entries())

    def at(self, permission: str, pattern: str) -> bool:
        return permission in self.at_pattern(parse_pattern(pattern))

    def narrow(self, other: "Access") -> "Access":
        patterns = {"*": ("all", "")}
        for pattern, _ in self.entries() + other.entries():
            patterns[key_of(pattern)] = pattern
        return Access([(p, self.at_pattern(p) & other.at_pattern(p)) for p in patterns.values()]).canonical()

    def union(self, other: "Access") -> "Access":
        """What either allows, channel by channel."""
        patterns = {"*": ("all", "")}
        for pattern, _ in self.entries() + other.entries():
            patterns[key_of(pattern)] = pattern
        return Access([(p, self.at_pattern(p) | other.at_pattern(p)) for p in patterns.values()]).canonical()

    def summary(self) -> Dict[str, List[str]]:
        named = sorted(((key_of(p), s) for p, s in self.entries()), key=lambda item: (item[0] != "*", item[0]))
        return {name: sorted(perms, key=ORDER.get) for name, perms in named}


FULL = Access.of("all")

PHRASE = {"read": "read {}", "post": "post in {}", "react": "react in {}", "label": "label in {}",
          "sync": "sync in {}", "manage": "manage {}"}


def authorize(access: Access, permission: str, channel: str, hidden: Optional[BoardError] = None) -> None:
    """Refuse unless `access` allows `permission` in `channel`; a caller who can't read it sees `hidden` instead."""
    if hidden is not None and not access.readable(channel):
        raise hidden
    if not access.can(permission, channel):
        raise forbidden(f"this token can't {PHRASE[permission].format(channel)}")


def parse_can(header: str, name: str = "x-board-can") -> Dict[str, Grant]:
    """`dev/=read,post;ci/=read`: each pattern and its permissions, or `all`."""
    if len(header) > CAN_MAX:
        raise invalid_can(f"{name} is longer than {CAN_MAX} characters")
    entries = [entry.strip() for entry in header.split(";")]
    if all(entry == "" for entry in entries):
        raise invalid_can(f"{name} is empty: write pattern=permissions, like dev/=read,post")
    out: Dict[str, Grant] = {}
    for entry in entries:
        if not entry:
            continue
        if "=" not in entry:
            raise invalid_can(f"{name} entry {entry} needs =: write pattern=permissions, like dev/=read,post")
        pattern, _, listed = (part.strip() for part in entry.partition("="))
        if pattern in out:
            raise invalid_can(f"{name} lists {pattern} twice")
        parse_pattern(pattern)
        permissions = [p.strip() for p in listed.split(",")] if listed else []
        if permissions == ["all"]:
            out[pattern] = "all"
            continue
        for permission in permissions:
            if permission not in ORDER:
                raise invalid_can(f"{name}: unknown permission {permission or '(empty)'}: use {', '.join(PERMISSIONS)}, or all")
        out[pattern] = permissions
    return out


def can_text(access: Access) -> str:
    entries = [f"{pattern}={','.join(perms)}" for pattern, perms in access.summary().items()]
    return ";".join(entries) if entries else "*="
