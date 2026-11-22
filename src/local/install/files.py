import json
import os
import re
from typing import List, NamedTuple, Optional

from contract.platform import PastorError

PASTOR_SCRIPT = re.compile(r"/local/hooks/(session|pre|post|linger|rewake)\.sh\b")
PASTOR_ROUTE = re.compile(r"^http://127\.0\.0\.1:\d+/hook/[a-z-]+\?harness=")
TABLE_END = re.compile(r"^\s*($|#|\[)")
HEADING = re.compile(r"^#{1,2}\s")


class Hook(NamedTuple):
    event: str
    handler: dict
    matcher: Optional[str] = None


class Change(NamedTuple):
    path: str
    old: Optional[str]
    new: str


def read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return None


def write(change: Change) -> str:
    if change.old == change.new:
        return f"unchanged {change.path}"
    target = os.path.realpath(change.path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + ".pastor-tmp"
    with open(temporary, "w", encoding="utf-8") as out:
        out.write(change.new)
    if change.old is not None:
        os.chmod(temporary, os.stat(target).st_mode & 0o7777)
    os.replace(temporary, target)
    return f"wrote {change.path}"


def is_pastor(handler) -> bool:
    if not isinstance(handler, dict):
        return False
    return bool(PASTOR_SCRIPT.search(str(handler.get("command", ""))) or PASTOR_ROUTE.match(str(handler.get("url", ""))))


def merge_hooks(hooks: dict, ours: List[Hook], path: str) -> dict:
    merged = dict(hooks)
    events = {}
    for hook in ours:
        events.setdefault(hook.event, []).append(hook)
    for same in events.values():
        hook = same[0]
        groups = merged.get(hook.event, [])
        if not isinstance(groups, list):
            raise _not_shaped(path, f"hooks.{hook.event} is not a list")
        kept: list = []
        at = None
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not any(is_pastor(h) for h in handlers):
                kept.append(group)
                continue
            at = len(kept) if at is None else at
            theirs = [h for h in handlers if not is_pastor(h)]
            if theirs:
                kept.append({**group, "hooks": theirs})
        handlers = [h.handler for h in same]
        group = {"matcher": hook.matcher, "hooks": handlers} if hook.matcher else {"hooks": handlers}
        kept.insert(len(kept) if at is None else at, group)
        merged[hook.event] = kept
    return merged


def json_object(text: Optional[str], path: str) -> dict:
    if text is None or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _not_shaped(path, f"it is not valid JSON ({exc})") from None
    if not isinstance(data, dict):
        raise _not_shaped(path, "it is not a JSON object")
    return data


def object_at(data: dict, key: str, path: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise _not_shaped(path, f"{key} is not an object")
    return value


def json_text(old_text: Optional[str], old: dict, new: dict) -> str:
    if old_text is not None and old == new:
        return old_text
    return json.dumps(new, indent=2, ensure_ascii=False) + "\n"


def with_section(text: Optional[str], heading: str, section: str) -> str:
    lines = (text or "").splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip() == heading]
    if not starts:
        base = (text or "").rstrip("\n")
        return f"{base}\n\n{section}" if base else section
    rest: List[str] = []
    for n, start in enumerate(starts):
        end = next((j for j in range(start + 1, len(lines)) if HEADING.match(lines[j])), len(lines))
        rest.extend(lines[end:starts[n + 1] if n + 1 < len(starts) else len(lines)])
    return "".join(lines[:starts[0]]) + section + ("\n" if rest else "") + "".join(rest)


def with_table(text: Optional[str], header: re.Pattern, table: str) -> str:
    lines = (text or "").splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if header.match(line)), None)
    if start is None:
        base = (text or "").rstrip("\n")
        return f"{base}\n\n{table}" if base else table
    end = next((j for j in range(start + 1, len(lines)) if TABLE_END.match(lines[j])), len(lines))
    return "".join(lines[:start]) + table + "".join(lines[end:])


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{key}={toml_value(item)}" for key, item in value.items()) + "}"
    raise TypeError(f"no TOML form for {type(value).__name__}")


def _not_shaped(path: str, why: str) -> PastorError:
    return PastorError("invalid_input", f"{path} was left as it is: {why}",
                       "Fix or move that file, then run pastor install again.")
