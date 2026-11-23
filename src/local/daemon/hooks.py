import time
from typing import Callable, List, NamedTuple, Optional, Tuple, Union

from local import adapters
from local.daemon.model import HARNESSES, Entry, Session
from local.daemon.seams import denied
from contract.platform import bounded, log_event, now_ms

PID_MAX = 2 ** 31 - 1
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
        return bounded(self.query.get("ppid", ""), 2, PID_MAX)


class Reply(NamedTuple):
    body: Union[dict, str]
    delivered: Optional[Tuple[Session, List[Entry], str]] = None


def _arrive(d, req: Request, event: Optional[str]) -> Session:
    s = d.state.session(req.harness, adapters.verb(req.harness, "identify")(req.body), req.ppid)
    if event == adapters.END and s.takeover:
        event = adapters.STOP
    if event:
        d.signal(s, *d.state.step(s, event))
    d.settle(s)
    return s


def pre_tool(d, req: Request) -> Reply:
    main = not req.body.get("agent_id")
    s = _arrive(d, req, "turn" if main else None)
    s.tool_ms = now_ms()
    s.calls += 1
    reply = d.guard.pre_tool(s, req.body.get("tool_name") or "", req.body.get("tool_input") or {})
    if main and not denied(reply):
        d.signal(s, *d.state.step(s, "tool_pre"))
    return Reply(reply)


def post_tool(d, req: Request) -> Reply:
    s = _arrive(d, req, None if req.body.get("agent_id") else "tool_post")
    s.tool_ms = now_ms()
    if req.body.get("agent_id"):
        return Reply({})
    entries = d.admit(s, d.state.due(s, NOW))
    if not entries:
        return Reply({})
    text = d.state.take(s, entries)
    log_event("delivery.boundary", agent=s.agent, messages=[e.id for e in entries])
    return Reply(adapters.verb(req.harness, "inject")(text), (s, entries, BOUNDARY))


def _park(d, req: Request, via: str, seconds: float) -> Tuple[Session, List[Entry], str]:
    s = _arrive(d, req, "stop")
    d.at_stop(s, req.body.get("hook_event_name") or "Stop")
    waiter = d.state.open_waiter(s, req.alive)
    d.signal(s, "waiter_open")
    log_event("daemon.waiter", via=via, agent=s.agent, seconds=seconds)
    deadline = time.monotonic() + seconds
    try:
        while True:
            entries = d.state.wait(waiter, s, deadline)
            if not entries:
                return s, [], ""
            admitted = d.admit(s, entries)
            if admitted:
                log_event("wake.rewake", agent=s.agent, via=via, messages=[e.id for e in admitted])
                return s, admitted, adapters.verb(req.harness, "wake")(d.state.take(s, admitted))
            time.sleep(1.0)
    finally:
        d.state.close_waiter(waiter)
        d.signal(s, "waiter_closed")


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
    adapter = adapters.load(req.harness)
    if adapter is None:
        _arrive(d, req, SESSION_EVENTS.get(req.body.get("hook_event_name") or ""))
        return Reply({})
    signal = adapter.presence(req.body)
    kind = signal.kind if signal else None
    s = _arrive(d, req, adapters.STOP if kind in (adapters.LIMITED, adapters.TROUBLE) else kind)
    if kind in (adapters.LIMITED, adapters.TROUBLE):
        d.usage_signal(s, signal)
    elif kind == adapters.END and not s.takeover:
        d.work.at_end(s)
    elif req.body.get("hook_event_name") == "StopFailure":
        log_event("daemon.stop_failure", agent=s.agent, error=req.body.get("error"))
    return Reply({})


def status_line(d, req: Request) -> Reply:
    s = _arrive(d, req, None)
    found = adapters.verb(req.harness, "presence")(req.body)
    if found and found.kind == adapters.USAGE:
        d.usage_signal(s, found)
    return Reply({})


def pre_push(d, req: Request) -> Reply:
    return Reply(d.guard.pre_push(req.body.get("root") or "", req.body.get("remote") or "origin",
                                  [u for u in req.body.get("updates") or [] if isinstance(u, dict)]))


HOOKS = {
    ("POST", "/hook/pre-tool"): pre_tool,
    ("POST", "/hook/post-tool"): post_tool,
    ("GET", "/hook/wait"): wait,
    ("POST", "/hook/wait"): wait,
    ("POST", "/hook/linger"): linger,
    ("POST", "/hook/session"): session,
    ("POST", "/hook/pre-push"): pre_push,
    ("POST", "/hook/statusline"): status_line,
}
