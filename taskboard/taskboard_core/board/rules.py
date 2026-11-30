from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .errors import invalid

CHANNEL_PATH_MAX = 2048
MESSAGE_TEXT_MAX = 10_000
LABEL_KEY_MAX = 64
LABEL_VALUE_MAX = 256
LABEL_CONDITIONS_MAX = 16
RESERVED_LABEL_PREFIX = "board."
REF_MAX = 128
CLIENT_ID_MAX = 200

SEGMENT = r"[a-z0-9][a-z0-9_-]*"
CHANNEL = re.compile(rf"^{SEGMENT}(?:/{SEGMENT})*$")
LABEL_KEY = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
LABEL_FILTER = re.compile(r"^[a-z0-9][a-z0-9_.-]*(=.*)?$")
EMOJI = re.compile(r"^[a-z0-9_+-]+$")
INHERITED = {"constructor", "__proto__", "prototype", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable",
             "toLocaleString", "toString", "valueOf", "__defineGetter__", "__defineSetter__",
             "__lookupGetter__", "__lookupSetter__"}
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def storable(value: str) -> bool:
    """Whether a string can be kept as sent: no NUL and no lone surrogate, as every Board store requires."""
    return "\x00" not in value and not LONE_SURROGATE.search(value)


def channel_path(value: Any, what: str = "channel") -> str:
    if not isinstance(value, str) or len(value) > CHANNEL_PATH_MAX or not CHANNEL.match(value):
        raise invalid(f"{what}: invalid channel path")
    return value


def ref(value: Any, what: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= REF_MAX:
        raise invalid(f"{what} is a string of 1 to {REF_MAX} characters")
    return value


def text(value: Any, what: str = "text", allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise invalid(f"{what} is a string")
    if not storable(value):
        raise invalid(f"message {what} has a NUL character or a lone surrogate")
    if not allow_empty and not value.strip():
        raise invalid("message text is empty")
    if len(value) > MESSAGE_TEXT_MAX:
        raise invalid(f"message {what} is longer than {MESSAGE_TEXT_MAX} characters")
    return value


def label_key(value: Any) -> str:
    if (not isinstance(value, str) or not value or len(value) > LABEL_KEY_MAX or not LABEL_KEY.match(value)):
        raise invalid(f"{value!r} isn't a label key: one is 1 to {LABEL_KEY_MAX} lowercase letters, numbers, ., _, and -, "
                      "starting with a letter or number")
    if value in INHERITED:
        raise invalid("label key is a reserved name")
    return value


def label_value(value: Any, new: bool = True) -> str:
    if not isinstance(value, str):
        raise invalid("a label value is a string")
    if len(value) > LABEL_VALUE_MAX:
        raise invalid(f"a label value is at most {LABEL_VALUE_MAX} characters, and this one has {len(value)}")
    if not storable(value):
        raise invalid("label value has a NUL character or a lone surrogate")
    if new and CONTROL.search(value):
        raise invalid("label value has a control character")
    return value


def labels(value: Any, new: bool = True) -> Dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise invalid("labels are an object of key to value")
    return {label_key(k): label_value(v, new) for k, v in value.items()}


def emoji(value: Any) -> str:
    if not isinstance(value, str):
        raise invalid("invalid emoji name")
    name = value.strip(":")
    if not name or len(name) > 64 or not EMOJI.match(name):
        raise invalid("invalid emoji name")
    if name in INHERITED:
        raise invalid("emoji name is a reserved name")
    return name


def label_filters(values: List[str]) -> List[tuple]:
    out = []
    for value in values:
        if not LABEL_FILTER.match(value):
            raise invalid("label filters look like key, key=value, or key=a|b")
        if "=" in value:
            key, _, rest = value.partition("=")
            out.append((key, rest.split("|")))
        else:
            out.append((value, None))
    return out


def positive_int(value: Any, what: str, low: int = 1, high: Optional[int] = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise invalid(f"{what} is a whole number") from None
    if isinstance(value, float) and value != number or isinstance(value, str) and value.strip() != str(number):
        raise invalid(f"{what} is a whole number")
    if number < low or high is not None and number > high:
        raise invalid(f"{what} is between {low} and {high}" if high else f"{what} is at least {low}")
    return number


def flag(value: Any, what: str) -> bool:
    if value in ("true", "1"):
        return True
    if value in ("false", "0"):
        return False
    raise invalid(f"{what} is true or false")


def boolean(value: Any, what: str) -> Optional[bool]:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise invalid(f"{what} is true or false")
    return value


def strict(body: Any, allowed: set, what: str = "body") -> dict:
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise invalid(f"the {what} is a JSON object")
    unknown = set(body) - allowed
    if unknown:
        raise invalid(f"unknown field {sorted(unknown)[0]}")
    return body
