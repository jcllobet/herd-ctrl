import json
import math
import os
import re
import secrets
import stat
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Mapping, NamedTuple, Optional, Tuple


class PastorError(Exception):
    def __init__(self, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message, "hint": self.hint}


class FakeClock:
    def __init__(self, ms: int):
        self.ms = ms

    def advance(self, ms: int) -> None:
        self.ms += ms


_fake: Optional[FakeClock] = None


def now_ms() -> int:
    fake = _fake
    return fake.ms if fake is not None else time.time_ns() // 1_000_000


RESET_HORIZON_MS = 8 * 24 * 60 * 60 * 1000


def read_regular(path: str, limit: int, start: int = 0, tail: bool = False) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError):
        return b""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return b""
        os.lseek(fd, max(0, info.st_size - limit) if tail else start, os.SEEK_SET)
        chunks, left = [], limit
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def bounded(value, low: int, high: int, scale: int = 1) -> Optional[int]:
    if isinstance(value, str):
        value = int(value) if re.fullmatch(r"[0-9]{1,30}", value) else None
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        return None
    scaled = value * scale
    if not low <= scaled <= high:
        return None
    return int(scaled)


def reset_at(value, scale: int = 1) -> Optional[int]:
    return bounded(value, 1, now_ms() + RESET_HORIZON_MS, scale)


@contextmanager
def fake_clock(start_ms: int = 1_795_238_900_000) -> Iterator[FakeClock]:
    global _fake
    previous, _fake = _fake, FakeClock(start_ms)
    try:
        yield _fake
    finally:
        _fake = previous


CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RANDOM_BITS = 80
_id_lock = threading.Lock()
_last_id = 0


def _encode(value: int) -> str:
    return "".join(CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))


def _decode(text: str) -> int:
    value = 0
    for char in text:
        value = value * 32 + CROCKFORD.index(char)
    return value


def new_id(prefix: str = "", after: Optional[str] = None) -> str:
    global _last_id
    with _id_lock:
        floor = max(_last_id, _decode(after)) if after else _last_id
        value = (now_ms() << _RANDOM_BITS) | secrets.randbits(_RANDOM_BITS)
        _last_id = value if value > floor else floor + 1
        return prefix + _encode(_last_id)


def log_event(event: str, **fields) -> None:
    if os.environ.get("PASTOR_LOG") != "off":
        print(json.dumps({"at_ms": now_ms(), "event": event, **fields}, default=str), file=sys.stderr, flush=True)


class Config(NamedTuple):
    home: str
    hub_url: str
    db: str
    bind: str
    port: int
    owners: Tuple[str, ...]


OWNER_NAME = re.compile(r"^(?!hub$)[a-z0-9][a-z0-9_-]{0,31}$")


def load_config(env: Optional[Mapping[str, str]] = None) -> Config:
    env = os.environ if env is None else env
    port_text = env.get("PASTOR_PORT") or env.get("PORT") or "8787"
    if not re.fullmatch(r"[0-9]{1,5}", port_text) or int(port_text) > 65535:
        raise PastorError("invalid_input", f"port must be 0 to 65535, got {port_text!r}",
                          "Set PASTOR_PORT (or PORT on Render) to a number, or pass --port.")
    owners = tuple(name.strip() for name in env.get("PASTOR_OWNERS", "jesus,jan").split(",") if name.strip())
    bad = [name for name in owners if not OWNER_NAME.match(name)]
    if bad or not owners:
        raise PastorError("invalid_input",
                          f"owner names must be lowercase letters, digits, - or _, other than hub: {bad}",
                          "Set PASTOR_OWNERS to a comma-separated list such as jesus,jan.")
    return Config(
        home=env.get("PASTOR_HOME") or os.path.join(os.path.expanduser("~"), ".pastor"),
        hub_url=env.get("PASTOR_HUB_URL", ""),
        db=env.get("PASTOR_DB", ""),
        bind=env.get("PASTOR_BIND", "127.0.0.1"),
        port=int(port_text),
        owners=owners,
    )
