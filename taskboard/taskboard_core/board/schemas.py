from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from . import rules
from .errors import BoardError, forbidden, invalid
from .formats import FORMATS

BYTES_MAX = 32_768
NODES_MAX = 512
SUBSCHEMAS_MAX = 64
DEPTH_MAX = 16
SCHEMAS_MAX = 500
NAME = r"[a-z][a-z0-9._-]{0,79}"
SCHEMA_NAME = re.compile(rf"^{NAME}$")
SCHEMA_ID = re.compile(rf"^({NAME})@([1-9][0-9]{{0,4}})$")
COMMIT_SHA = {"type": "string", "pattern": "^(?:[0-9a-f]{40}|[0-9a-f]{64})$", "description": "Full lowercase commit SHA"}
BUILT_INS = [
    {"name": "git-commit", "version": 1, "description": "A Git commit, by its full SHA and the first line of its message.",
     "schema": {"type": "object", "additionalProperties": False, "required": ["sha", "title"],
                "properties": {"sha": COMMIT_SHA, "title": {"type": "string", "minLength": 1, "maxLength": 1024}}}},
    {"name": "vercel-deployment", "version": 1,
     "description": "A Vercel deployment, by its URL and optionally the commit it was built from.",
     "schema": {"type": "object", "additionalProperties": False, "required": ["url"],
                "properties": {"url": {"type": "string", "format": "uri", "pattern": "^https://", "maxLength": 2048},
                               "gitSha": COMMIT_SHA}}},
]
TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


def parse_id(value: str) -> Optional[tuple]:
    found = SCHEMA_ID.match(value)
    return (found.group(1), int(found.group(2))) if found else None


def is_object(value: Any) -> bool:
    return isinstance(value, dict)


def is_subschema(value: Any) -> bool:
    return isinstance(value, (dict, bool))


def is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def schema_list(value: Any) -> bool:
    return isinstance(value, list) and len(value) > 0 and all(is_subschema(v) for v in value)


KEYWORDS = {
    "$schema": ("a string", lambda v: isinstance(v, str)),
    "title": ("a string", lambda v: isinstance(v, str)),
    "description": ("a string", lambda v: isinstance(v, str)),
    "type": ("object, array, string, number, integer, boolean, or null, or a list of them",
             lambda v: v in TYPES if isinstance(v, str) else isinstance(v, list) and len(v) > 0
             and all(isinstance(t, str) and t in TYPES for t in v) and len(set(v)) == len(v)),
    "properties": ("an object of schemas, by property", lambda v: is_object(v) and all(is_subschema(c) for c in v.values())),
    "required": ("a list of property names, each once",
                 lambda v: isinstance(v, list) and all(isinstance(n, str) for n in v) and len(set(v)) == len(v)),
    "additionalProperties": ("a schema, or true or false", is_subschema),
    "items": ("one schema for every item", is_subschema),
    "minItems": ("a whole number, 0 or more", is_count), "maxItems": ("a whole number, 0 or more", is_count),
    "minLength": ("a whole number, 0 or more", is_count), "maxLength": ("a whole number, 0 or more", is_count),
    "minimum": ("a number", is_number), "maximum": ("a number", is_number),
    "exclusiveMinimum": ("a number", is_number), "exclusiveMaximum": ("a number", is_number),
    "multipleOf": ("a number above 0", lambda v: is_number(v) and v > 0),
    "enum": ("a list of at least one value", lambda v: isinstance(v, list) and len(v) > 0),
    "const": ("any value", lambda v: True),
    "oneOf": ("a list of at least one schema", schema_list), "anyOf": ("a list of at least one schema", schema_list),
    "allOf": ("a list of at least one schema", schema_list),
    "not": ("a schema", is_subschema),
    "format": ("one of " + ", ".join(FORMATS), lambda v: v in FORMATS),
}


class Problem(Exception):
    pass


def check_definition(schema: Any) -> Optional[str]:
    """Why a definition can't be registered, or None: an object schema, small, in structural keywords only."""
    if not is_object(schema) or schema.get("type") != "object":
        return 'a schema describes a JSON object: give it "type": "object"'
    if len(json.dumps(schema, separators=(",", ":"), ensure_ascii=False).encode()) > BYTES_MAX:
        return f"a schema is at most {BYTES_MAX} bytes of JSON"
    counts = {"nodes": 0, "subschemas": 0}

    def counted(depth: int) -> None:
        counts["nodes"] += 1
        if counts["nodes"] > NODES_MAX or depth > DEPTH_MAX:
            raise Problem(f"a schema has at most {NODES_MAX} nodes and {DEPTH_MAX} levels")

    def kept(value: Any) -> None:
        if isinstance(value, str) and not rules.storable(value):
            raise Problem("a schema has a NUL character or a lone surrogate in its text")

    def data(value: Any, depth: int) -> None:
        counted(depth)
        kept(value)
        if isinstance(value, dict):
            for key, child in value.items():
                kept(key)
                data(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                data(child, depth + 1)

    def visit(value: Any, depth: int, at: str, properties: bool) -> None:
        counted(depth)
        kept(value)
        if isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, depth + 1, f"{at}/{index}", False)
            return
        if not isinstance(value, dict):
            return
        if properties:
            for name, child in value.items():
                kept(name)
                visit(child, depth + 1, f"{at}/{name}", False)
            return
        counts["subschemas"] += 1
        if counts["subschemas"] > SUBSCHEMAS_MAX:
            raise Problem(f"a schema has at most {SUBSCHEMAS_MAX} subschemas")
        for keyword, child in value.items():
            rule = KEYWORDS.get(keyword)
            where = f" (at {at})" if at else ""
            if rule is None:
                raise Problem(f'schemas don\'t take "{keyword}"{where}: no references, patterns, uniqueItems, or keywords of your own')
            if not rule[1](child):
                raise Problem(f'"{keyword}"{" at " + at if at else ""} takes {rule[0]}')
            if keyword in ("enum", "const"):
                data(child, depth + 1)
            else:
                visit(child, depth + 1, f"{at}/{keyword}", keyword == "properties")

    try:
        visit(schema, 0, "", False)
    except Problem as problem:
        return str(problem)
    return None


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (int, float)):
        return "integer" if float(value).is_integer() else "number"
    return "string"


def is_type(value: Any, wanted: Any) -> bool:
    actual = type_of(value)
    return actual == wanted or wanted == "number" and actual == "integer"


def same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def shown(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 40 else text[:39] + "…"


def one_of(values: list) -> str:
    listed = [shown(v) for v in values[:6]]
    if len(values) > 6:
        return f"one of {', '.join(listed)}, …"
    if len(listed) <= 2:
        return " or ".join(listed)
    return f"{', '.join(listed[:-1])}, or {listed[-1]}"


def named(kind: Any) -> str:
    kinds = kind if isinstance(kind, list) else [kind]
    return " or ".join("null" if k == "null" else f"{'an' if str(k)[0] in 'aeio' else 'a'} {k}" for k in kinds)


def check_value(schema: Any, value: Any, at: str = "") -> Optional[str]:
    """Why `value` doesn't match `schema`, said of the field it's wrong in, or None when it does."""
    it = at or "it"
    if schema is True:
        return None
    if schema is False:
        return f"{it} isn't allowed"
    if not isinstance(schema, dict):
        return None

    def within(key) -> str:
        return f"{at}[{key}]" if isinstance(key, int) else f"{at}.{key}" if at else key

    kind = schema.get("type")
    if kind is not None and not any(is_type(value, k) for k in (kind if isinstance(kind, list) else [kind])):
        return f"{it} must be {named(kind)}"
    if "const" in schema and not same(value, schema["const"]):
        return f"{it} must be {shown(schema['const'])}"
    if isinstance(schema.get("enum"), list) and not any(same(value, v) for v in schema["enum"]):
        return f"{it} must be {one_of(schema['enum'])}"
    if isinstance(value, str):
        length = len(value)
        if is_number(schema.get("minLength")) and length < schema["minLength"]:
            return f"{it} must be at least {schema['minLength']} characters"
        if is_number(schema.get("maxLength")) and length > schema["maxLength"]:
            return f"{it} must be at most {schema['maxLength']} characters"
        fmt = schema.get("format")
        if isinstance(fmt, str) and fmt in FORMATS and not FORMATS[fmt](value):
            return f"{it} must be {'an' if fmt[0] in 'aeiu' else 'a'} {fmt}"
        if isinstance(schema.get("pattern"), str) and not re.search(schema["pattern"], value):
            return f"{it} must match {schema['pattern']}"
    if is_number(value) and not isinstance(value, bool):
        checks = (("minimum", lambda v, s: v < s, "at least"), ("maximum", lambda v, s: v > s, "at most"),
                  ("exclusiveMinimum", lambda v, s: v <= s, "above"), ("exclusiveMaximum", lambda v, s: v >= s, "below"))
        for key, fails, word in checks:
            if is_number(schema.get(key)) and fails(value, schema[key]):
                return f"{it} must be {word} {schema[key]}"
        if is_number(schema.get("multipleOf")) and not float(value / schema["multipleOf"]).is_integer():
            return f"{it} must be a multiple of {schema['multipleOf']}"
    if isinstance(value, list):
        if is_number(schema.get("minItems")) and len(value) < schema["minItems"]:
            return f"{it} must have at least {schema['minItems']} items"
        if is_number(schema.get("maxItems")) and len(value) > schema["maxItems"]:
            return f"{it} must have at most {schema['maxItems']} items"
        items = schema.get("items")
        if items is not None:
            places = items if isinstance(items, list) else None
            for index in range(min(len(places), len(value)) if places else len(value)):
                problem = check_value(places[index] if places else items, value[index], within(index))
                if problem:
                    return problem
    if isinstance(value, dict):
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for name in schema.get("required") or []:
            if isinstance(name, str) and name not in value:
                return f"{within(name)} is missing"
        for name, child in value.items():
            if name in properties:
                problem = check_value(properties[name], child, within(name))
                if problem:
                    return problem
            elif "additionalProperties" in schema:
                if schema["additionalProperties"] is False:
                    return f"{within(name)} isn't one of its fields"
                problem = check_value(schema["additionalProperties"], child, within(name))
                if problem:
                    return problem
    for one in schema.get("allOf") or []:
        problem = check_value(one, value, at)
        if problem:
            return problem
    for keyword in ("anyOf", "oneOf"):
        options = schema.get(keyword)
        if not isinstance(options, list):
            continue
        problems = [check_value(one, value, at) for one in options]
        matched = problems.count(None)
        if matched == 0:
            distinct = list(dict.fromkeys(problems))[:4]
            return problems[0] if len(problems) == 1 else f"{it} matches none of the {len(problems)} it can be: {'; '.join(distinct)}"
        if keyword == "oneOf" and matched > 1:
            return f"{it} matches {matched} of the {len(problems)} it can be, and must match one"
    if "not" in schema and check_value(schema["not"], value, at) is None:
        return f"{it} matches what it must not"
    return None


OPENING = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
BLOCK_INFO = re.compile(r"^json#(\S*)")
QUOTED = re.compile(r"^ {0,3}>[ \t]?")
ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?: {1,4}|\t|$)")
INTERRUPTS = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]|$)|([-*_])(?:[ \t]*\1){2,}[ \t]*$|<)")
CLOSING = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


def opens(line: str) -> Optional[dict]:
    found = OPENING.match(line)
    if not found or found.group(2)[0] == "`" and "`" in found.group(3):
        return None
    return {"fence": found.group(2), "info": found.group(3).strip()}


def closes(line: str, fence: dict) -> bool:
    found = CLOSING.match(line)
    return found is not None and found.group(1)[0] == fence["fence"][0] and len(found.group(1)) >= len(fence["fence"])


def read_block(block_id: str, source: str) -> dict:
    named_id = parse_id(block_id)
    if not named_id:
        return {"problem": f"{block_id or 'json#'} names no schema: one is name@version, like sandbox@1"}
    out = {"name": named_id[0], "version": named_id[1]}
    try:
        parsed = json.loads(source)
    except ValueError:
        return dict(out, problem=f"the {block_id} block isn't JSON")
    if not isinstance(parsed, dict):
        return dict(out, problem=f"the {block_id} block isn't a JSON object")
    return dict(out, data=parsed)


def find_blocks(text: str) -> List[dict]:
    """Each top-level code fence whose info string is `json#<name>@<version>`, as CommonMark reads fences."""
    blocks: List[dict] = []
    state = {"open": None, "container": None, "item": 0, "nested": None, "paragraph": False}

    def emit(opened: dict, source_end: int, end: int, unclosed: bool = False) -> None:
        found = BLOCK_INFO.match(opened["info"])
        if not found:
            return
        block_id = found.group(1)
        source = text[opened["content"]:max(opened["content"], source_end)]
        if unclosed:
            named_id = parse_id(block_id)
            extra = {"name": named_id[0], "version": named_id[1]} if named_id else {}
            body = dict(extra, problem=f"the {block_id} block's fence never closes")
        else:
            body = read_block(block_id, source)
        blocks.append(dict(body, id=block_id, source=source, start=opened["start"], end=end))

    def plain(line: str) -> bool:
        return bool(line.strip()) and opens(line) is None and not QUOTED.match(line) and not ITEM.match(line) \
            and not INTERRUPTS.match(line)

    def within(line: str) -> Optional[str]:
        quoted = QUOTED.match(line)
        if quoted:
            if state["container"] != "quote":
                state["nested"] = None
            state["container"] = "quote"
            return line[quoted.end():]
        if state["container"] == "item" and (not line.strip() or len(line) - len(line.lstrip()) >= state["item"]):
            return line[min(state["item"], len(line)):]
        if state["container"] is not None and state["paragraph"] and state["nested"] is None and plain(line):
            return line
        started = ITEM.match(line)
        state["nested"] = None
        state["container"] = "item" if started else None
        if not started:
            return None
        state["item"] = len(line) + 1 if started.end() == len(line) else started.end()
        return line[state["item"]:]

    at = 0
    while at <= len(text):
        newline = text.find("\n", at)
        end = len(text) if newline == -1 else newline
        line = text[at:end]
        if line.endswith("\r"):
            line = line[:-1]
        opened = state["open"]
        if opened:
            if closes(line, opened):
                emit(opened, at - 1, at + len(line))
                state["open"] = None
        else:
            inner = within(line)
            if inner is None:
                found = opens(line)
                if found:
                    state["open"] = dict(found, start=at, content=min(len(text), end + 1))
            elif state["nested"]:
                if closes(inner, state["nested"]):
                    state["nested"] = None
            else:
                state["nested"] = opens(inner)
            state["paragraph"] = inner is not None and state["nested"] is None and plain(inner)
        if newline == -1:
            break
        at = newline + 1
    if state["open"]:
        emit(state["open"], len(text), len(text), True)
    return blocks


def blocks_in(text: str) -> List[dict]:
    if "json#" not in text:
        return []
    return [{"schema": b["name"], "version": b["version"], "data": b["data"]} for b in find_blocks(text) if "data" in b]


class Schemas:
    """The board's schema registry: built-ins every board has, and versions registered for good."""

    def __init__(self, log):
        self.log = log
        log.db.execute("CREATE TABLE IF NOT EXISTS schemas (id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL, "
                       "description TEXT, schema TEXT NOT NULL, by TEXT, at TEXT)")

    def built_in(self, entry: dict) -> dict:
        return {"id": f"{entry['name']}@{entry['version']}", "name": entry["name"], "version": entry["version"],
                "description": entry["description"], "schema": entry["schema"], "builtIn": True, "by": None, "at": None}

    def row_view(self, row) -> dict:
        return {"id": row["id"], "name": row["name"], "version": row["version"], "description": row["description"],
                "schema": json.loads(row["schema"]), "builtIn": False, "by": row["by"], "at": row["at"]}

    def listing(self) -> dict:
        rows = self.log.db.execute("SELECT * FROM schemas ORDER BY name, version").fetchall()
        return {"schemas": [self.built_in(e) for e in BUILT_INS] + [self.row_view(r) for r in rows]}

    def one(self, schema_id: str) -> dict:
        if not parse_id(schema_id):
            raise BoardError(400, "invalid_schema_id", f"{schema_id} doesn't name a schema: one is name@version, like sandbox@1")
        for entry in BUILT_INS:
            if f"{entry['name']}@{entry['version']}" == schema_id:
                return self.built_in(entry)
        row = self.log.db.execute("SELECT * FROM schemas WHERE id=?", (schema_id,)).fetchone()
        if row is None:
            raise BoardError(404, "schema_not_found", f"schema not found: {schema_id}")
        return self.row_view(row)

    def register(self, caller, body: Any, now: str) -> dict:
        body = rules.strict(body, {"name", "version", "description", "schema"})
        name, version = body.get("name"), body.get("version")
        if not isinstance(name, str) or not SCHEMA_NAME.match(name):
            raise invalid("a schema name is lowercase letters, numbers, and ._-, starting with a letter")
        if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= 99_999:
            raise invalid("version is a whole number, 1 or more")
        description = body.get("description")
        if description is not None and (not isinstance(description, str) or not description or not rules.storable(description)
                                        or len(description) > 2000):
            raise invalid("description is 1 to 2000 characters")
        if not isinstance(body.get("schema"), dict):
            raise invalid("schema is a JSON Schema object")
        if not caller.access.everywhere("manage"):
            raise forbidden("this token can't register schemas: it needs manage at *")
        if any(entry["name"] == name for entry in BUILT_INS):
            raise BoardError(409, "reserved_schema", f"{name} is a built-in schema: register yours under another name")
        problem = check_definition(body["schema"])
        if problem:
            raise BoardError(400, "invalid_schema", problem)
        schema_id = f"{name}@{version}"
        with self.log.lock:
            row = self.log.db.execute("SELECT * FROM schemas WHERE id=?", (schema_id,)).fetchone()
            if row is not None:
                if canonical(json.loads(row["schema"])) != canonical(body["schema"]):
                    raise BoardError(409, "schema_immutable", f"{schema_id} is registered with another definition, and a "
                                                              "version never changes: register a new version")
                if row["description"] != description:
                    raise BoardError(409, "schema_immutable", f"{schema_id} is registered with another description, and a "
                                                              "version never changes: register a new version")
                return {"schema": self.row_view(row), "created": False}
            if self.log.db.execute("SELECT COUNT(*) FROM schemas").fetchone()[0] >= SCHEMAS_MAX:
                raise invalid(f"a board registers at most {SCHEMAS_MAX} schema versions")
            self.log.db.execute("INSERT INTO schemas VALUES (?,?,?,?,?,?,?)",
                                (schema_id, name, version, description, json.dumps(body["schema"]), caller.actor, now))
        return {"schema": self.one(schema_id), "created": True}

    def check_text(self, text: str) -> List[dict]:
        """Refuse a write whose blocks don't name a schema here or don't match it; answer the blocks it carries."""
        if "json#" not in text:
            return []
        for found in find_blocks(text):
            if "problem" in found:
                raise BoardError(400, "invalid_block", found["problem"])
            try:
                definition = self.one(found["id"])["schema"]
            except BoardError as error:
                if error.status == 404:
                    raise BoardError(400, "schema_not_found",
                                     f"the {found['id']} block names a schema this board doesn't have") from None
                raise
            problem = check_value(definition, found["data"])
            if problem:
                raise BoardError(400, "invalid_block", f"the {found['id']} block doesn't match its schema: {problem}")
        return blocks_in(text)
