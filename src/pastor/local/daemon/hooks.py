import time
from typing import Callable, List, NamedTuple, Optional, Tuple, Union

from pastor.local.daemon.model import HARNESSES, Entry, Session
from pastor.local.daemon.seams import denied
from pastor.platform import log_event

BOUNDARY, REWAKE, LINGER = "tool_boundary_hook", "rewake_waiter", "linger_hook"
NOW = ("interrupt",)
SESSION_EVENTS = {"SessionStart": "start", "UserPromptSubmit": "prompt", "Stop": "stop", "SessionEnd": "end"}


class Request(NamedTuple):
    query: dict
    body: dict
    alive: Callable[[], bool]

    @property
    def harness(self) -> str:
        named = self.query.get("harness")
        if named in HARNESSES:
            return named
        return "codex" if "turn_id" in self.body else "claude-code"

    @property
    def ppid(self) -> Optional[int]:
        text = self.query.get("ppid", "")
        return int(text) if text.isdigit() else None


class Reply(NamedTuple):
    body: Union[dict, str]
    delivered: Optional[Tuple[Session, List[Entry], str]] = None


def _arrive(d, req: Request, event: Optional[str]) -> Session:
    s = d.state.session(req.harness, req.body, req.ppid)
    if event:
        d.signal(s, *d.state.step(s, event))
    d.settle(s)
    return s


def pre_tool(d, req: Request) -> Reply:
    main = not req.body.get("agent_id")
    s = _arrive(d, req, "turn" if main else None)
    reply = d.guard.pre_tool(s, req.body.get("tool_name") or "", req.body.get("tool_input") or {})
    if main and not denied(reply):
        d.signal(s, *d.state.step(s, "tool_pre"))
    return Reply(reply)


def post_tool(d, req: Request) -> Reply:
    if req.body.get("agent_id"):
        _arrive(d, req, None)
        return Reply({})
    s = _arrive(d, req, "tool_post")
    entries = d.state.due(s, NOW)
    if not entries:
        return Reply({})
    text = d.state.take(s, entries)
    log_event("delivery.boundary", agent=s.agent, messages=[e.id for e in entries])
    return Reply({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}},
                 (s, entries, BOUNDARY))


def _park(d, req: Request, via: str, seconds: float) -> Tuple[Session, List[Entry], str]:
    s = _arrive(d, req, "stop")
    waiter = d.state.open_waiter(s, req.alive)
    d.signal(s, "waiter_open")
    log_event("daemon.waiter", via=via, agent=s.agent, seconds=seconds)
    try:
        entries, text = d.state.wait(waiter, s, time.monotonic() + seconds)
    finally:
        d.state.close_waiter(waiter)
        d.signal(s, "waiter_closed")
    return s, entries, text


def wait(d, req: Request) -> Reply:
    s, entries, text = _park(d, req, REWAKE, d.wait_s)
    if not entries:
        return Reply(text)
    log_event("delivery.rewake", agent=s.agent, messages=[e.id for e in entries])
    return Reply(text, (s, entries, REWAKE))


def linger(d, req: Request) -> Reply:
    s, entries, text = _park(d, req, LINGER, d.linger_s)
    if not entries:
        return Reply({})
    log_event("delivery.linger", agent=s.agent, messages=[e.id for e in entries])
    return Reply({"decision": "block", "reason": text}, (s, entries, LINGER))


def session(d, req: Request) -> Reply:
    _arrive(d, req, SESSION_EVENTS.get(req.body.get("hook_event_name") or ""))
    return Reply({})


HOOKS = {
    ("POST", "/hook/pre-tool"): pre_tool,
    ("POST", "/hook/post-tool"): post_tool,
    ("GET", "/hook/wait"): wait,
    ("POST", "/hook/wait"): wait,
    ("POST", "/hook/linger"): linger,
    ("POST", "/hook/session"): session,
}
