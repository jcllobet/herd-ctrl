import os
import queue
import subprocess
import threading
from typing import Dict, List, Optional

from contract import parse
from local import guard, negotiator
from local.daemon.hub import Hub, HubUnreachable, Refused
from local.daemon.model import Session, redact
from local.daemon.state import OPEN_PHASES, State
from contract.platform import PastorError, log_event, new_id, now_ms

REFRESH_S = 2.0


def project_root(cwd: str) -> str:
    try:
        done = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                              timeout=3)
    except (OSError, subprocess.SubprocessError):
        return cwd
    top = done.stdout.strip()
    if done.returncode != 0 or not top:
        return cwd
    inside = os.path.relpath(os.path.realpath(cwd), top)
    depth = 0 if inside == os.curdir else len(inside.split(os.sep))
    return os.path.normpath(os.path.join(cwd, *[os.pardir] * depth))


def denied(reply: dict) -> bool:
    return reply.get("hookSpecificOutput", {}).get("permissionDecision") == guard.DENY


class Guard:
    def __init__(self, hub: Hub, state: State):
        self.hub, self.state = hub, state
        self.holds: Dict[str, dict] = {}
        self.trees: Dict[str, guard.Worktree] = {}
        self._roots: Dict[str, str] = {}

    def root(self, cwd: str) -> str:
        if cwd not in self._roots:
            self._roots[cwd] = project_root(cwd)
        return self._roots[cwd]

    def pre_tool(self, s: Session, tool_name: str, tool_input: dict) -> dict:
        if not s.cwd:
            return {}
        try:
            checked = guard.pre_tool(tool_name, tool_input, self.holds.get(s.key), root=self.root(s.cwd), cwd=s.cwd)
        except Exception as exc:
            log_event("daemon.guard", agent=s.agent, tool=tool_name, error=repr(exc))
            return {}
        for touch in checked.touches:
            self.hub.later(s, "/v1/touches", touch)
        return checked.reply

    def held(self, s: Session) -> List[str]:
        hold = self.holds.get(s.key) or {}
        return [f"{h['file']}#{h['symbol']}" for h in hold.get("holds", ()) if h["allowed"] != s.agent]

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(REFRESH_S):
            sessions = self.state.live()
            try:
                self._refresh_holds(sessions)
                self._watch(sessions)
            except Exception as exc:
                log_event("daemon.guard", error=repr(exc))

    def _refresh_holds(self, sessions: List[Session]) -> None:
        for s in sessions:
            try:
                status, body = self.hub.call_as(s, "/v1/hold", {})
            except (HubUnreachable, Refused):
                return
            if status == 200 and isinstance(body, dict):
                self.holds[s.key] = {**body, "fetched_ms": now_ms()}

    def _watch(self, sessions: List[Session]) -> None:
        latest: Dict[str, Session] = {}
        for s in sorted(sessions, key=lambda s: s.seen_ms):
            if s.cwd:
                latest[self.root(s.cwd)] = s
        for root, s in latest.items():
            try:
                touches, self.trees[root] = guard.scan_worktree(root, self.trees.get(root))
            except Exception as exc:
                log_event("daemon.guard", front_door="scan_worktree", error=repr(exc))
                continue
            for touch in touches:
                self.hub.later(s, "/v1/touches", touch._asdict())


class Negotiator:
    TRIGGERS = ("decision.opened", "decision.act")

    def __init__(self, hub: Hub, state: State):
        self.hub, self.state = hub, state
        self.built = True
        self._events: "queue.Queue[dict]" = queue.Queue()

    def consider(self, event: dict) -> None:
        if self.built and event.get("type") in self.TRIGGERS:
            self._events.put(event)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                event = self._events.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                for s in self._parties(event):
                    if self.built:
                        self._act(s, event)
            except Exception as exc:
                log_event("daemon.negotiator", error=repr(exc))

    def _parties(self, event: dict) -> List[Session]:
        decision = event.get("data") or {}
        if str(decision.get("phase", "")).split(".")[0] not in OPEN_PHASES:
            return []
        thread = decision.get("thread") or event.get("thread")
        with self.state.lock:
            parties = set(decision.get("standing") or [])
            parties |= {a for a, role in self.state.threads.get(thread, {}).items() if role == "party"}
        own_turn = event.get("type") == "decision.act"
        return [s for s in self.state.live() if s.agent in parties and (own_turn or s.agent != event.get("actor"))]

    def _show(self, s: Session, thread: Optional[str]) -> Optional[dict]:
        if not thread:
            return None
        try:
            status, body = self.hub.call_as(s, "/v1/threads/show", {"thread": thread})
        except (HubUnreachable, Refused) as exc:
            log_event("daemon.negotiator", thread=thread, error=repr(exc))
            return None
        if status != 200 or not isinstance(body, dict):
            log_event("daemon.negotiator", thread=thread, status=status)
            return None
        return body

    def _act(self, s: Session, event: dict) -> None:
        decision = event.get("data") or {}
        context = {"agent": s.agent, "owner": s.owner, "space": s.space, "cwd": s.cwd,
                   "transcript_path": s.transcript, "event": event}
        shown = self._show(s, decision.get("thread") or event.get("thread"))
        if shown is not None:
            context["thread"] = shown
        try:
            envelope = negotiator.next_act(decision, context)
        except NotImplementedError:
            self.built = False
            log_event("daemon.negotiator", state="not built")
            return
        except Exception as exc:
            log_event("daemon.negotiator", error=repr(exc))
            return
        if not envelope:
            return
        envelope = {**envelope, "id": envelope.get("id") or new_id(), "from": s.agent,
                    "text": redact(envelope.get("text", ""))}
        if "data" in envelope:
            envelope["data"] = redact(envelope["data"])
        try:
            parse("envelope@1", envelope)
        except PastorError as exc:
            log_event("daemon.negotiator", error=exc.message)
            return
        try:
            status, body = self.hub.call_as(s, "/v1/decide", envelope)
        except HubUnreachable:
            self.hub.later(s, "/v1/decide", envelope, keep=True)
            return
        except Refused as refused:
            status, body = refused.status, refused.payload
        if status >= 300:
            log_event("daemon.negotiator", status=status, error=body.get("error") if isinstance(body, dict) else None)
