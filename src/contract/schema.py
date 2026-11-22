import json
import math
from pathlib import Path
from typing import Any, Dict

from contract.platform import PastorError

SAFE_INTEGER = 2 ** 53 - 1

ANNOTATIONS = frozenset({"$schema", "$id", "title", "description"})
KEYWORDS = ANNOTATIONS | {"type", "enum", "required", "properties", "additionalProperties", "items", "minItems",
                          "maxItems", "minLength", "maxLength", "minimum"}
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) in (int, float),
    "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
}


def _type_names(schema: dict) -> list:
    declared = schema.get("type", [])
    return [declared] if isinstance(declared, str) else declared


def _check_keywords(schema: dict, where: str) -> None:
    unknown = sorted(set(schema) - KEYWORDS)
    if unknown:
        raise ValueError(f"{where} uses {unknown}, which contract.parse does not implement")
    bad_types = [name for name in _type_names(schema) if name not in TYPES]
    if bad_types:
        raise ValueError(f"{where} declares unknown types {bad_types}")
    for name, sub in schema.get("properties", {}).items():
        _check_keywords(sub, f"{where}.{name}")
    if "items" in schema:
        _check_keywords(schema["items"], f"{where}[]")


def load_schemas(folder: Path) -> Dict[str, dict]:
    schemas = {}
    for file in sorted(folder.glob("*.schema.json")):
        name = file.name[: -len(".schema.json")]
        schema = json.loads(file.read_text(encoding="utf-8"))
        if schema.get("$id") != name:
            raise ValueError(f"{file.name}: $id must be {name!r}")
        _check_keywords(schema, name)
        schemas[name] = schema
    return schemas


SCHEMAS = load_schemas(Path(__file__).with_name("schemas"))


class _Invalid(Exception):
    def __init__(self, path: str, problem: str):
        super().__init__(f"{path}: {problem}")


def _validate(schema: dict, value: Any, path: str) -> None:
    names = _type_names(schema)
    if names and not any(TYPES[name](value) for name in names):
        raise _Invalid(path, f"must be {' or '.join(names)}")
    if "enum" in schema and value not in schema["enum"]:
        raise _Invalid(path, "must be one of " + ", ".join(json.dumps(v) for v in schema["enum"]))
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise _Invalid(path, f"must have at least {schema['minLength']} characters")
        if len(value) > schema.get("maxLength", len(value)):
            raise _Invalid(path, f"must have at most {schema['maxLength']} characters")
    if type(value) in (int, float):
        if not math.isfinite(value) or abs(value) > SAFE_INTEGER:
            raise _Invalid(path, f"must be a finite number between -{SAFE_INTEGER} and {SAFE_INTEGER}")
        if value < schema.get("minimum", value):
            raise _Invalid(path, f"must be at least {schema['minimum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise _Invalid(path, f"must have at least {schema['minItems']} items")
        if len(value) > schema.get("maxItems", len(value)):
            raise _Invalid(path, f"must have at most {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                _validate(schema["items"], item, f"{path}[{i}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", ()):
            if name not in value:
                raise _Invalid(f"{path}.{name}", "is required")
        if schema.get("additionalProperties", True) is False:
            for name in value:
                if name not in properties:
                    raise _Invalid(f"{path}.{name}", "is not allowed")
        for name, sub in properties.items():
            if name in value:
                _validate(sub, value[name], f"{path}.{name}")


def parse(name: str, value: Any) -> Any:
    try:
        _validate(SCHEMAS[name], value, "$")
    except _Invalid as exc:
        raise PastorError("invalid_input", str(exc),
                          f"Send a body that matches {name}, in contract/schemas/{name}.schema.json.") from None
    return value
