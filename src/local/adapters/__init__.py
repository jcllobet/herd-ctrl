import importlib
from types import ModuleType
from typing import Dict, NamedTuple, Optional

VERBS = ("identify", "presence", "intent", "inject", "wake", "resume", "fork_ask", "board_verbs")
BUILT = "built"
BOARD = ("spawn", "send", "wait", "stop", "idle")
START, PROMPT, STOP, END, LIMITED, TROUBLE = "start", "prompt", "stop", "end", "limited", "trouble"
MODULES = {"claude-code": "local.adapters.claude_code"}


class Identity(NamedTuple):
    session_id: str
    cwd: str
    transcript: str


class Signal(NamedTuple):
    kind: str
    reason: Optional[str] = None
    resets_at_ms: Optional[int] = None
    source: Optional[str] = None
    detail: Optional[str] = None


def load(harness: str) -> Optional[ModuleType]:
    name = MODULES.get(harness)
    return importlib.import_module(name) if name else None


def stubs(adapter: ModuleType) -> Dict[str, str]:
    return {verb: when for verb, when in adapter.VERBS.items() if when != BUILT}
