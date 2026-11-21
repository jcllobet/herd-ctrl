import os
import subprocess
import threading
from collections import OrderedDict
from typing import Callable, Dict, List, Optional

from contract import parse
from local.daemon.hub import Hub, HubUnreachable, Refused
from local.daemon.model import DELIVERED, READ, Entry, Session, frame, receipt_update
from local.daemon.seams import Guard, Negotiator
from local.daemon.state import OPEN_PHASES, State
from contract.platform import PastorError, log_event, now_ms

REPLAY_MS = 10 * 60 * 1000
FLUSH_S = 0.2
HEARTBEAT_S = 20.0
SENT = "sent"
REMEMBERED = 512
UNREAD_PREVIEW = 200


class Daemon:
    def __init__(self, owner: str, owner_token: str, hub_url: str, home: str, *, linger_s: float = 30.0,
                 wait_s: float = 3000.0, space: Optional[str] = None):
        self.owner, self.home, self.linger_s, self.wait_s = owner, home, linger_s, wait_s
        self.state = State(owner, home)
        self.hub = Hub(hub_url, owner_token, self.state, space)
        self.guard = Guard(self.hub, self.state)
        self.negotiator = Negotiator(self.hub, self.state)
        self.stop = self.hub.stop
        self.started_ms = now_ms()
        self.fresh = self.state.cursor is None
        self._sent: "OrderedDict[str, dict]" = OrderedDict()
        self._events: Dict[str, Callable[[dict], None]] = {
            "message.sent": self._on_message,
            "receipt.updated": self._on_receipt,
            "thread.opened": self._on_thread,
            "thread.participant_joined": self._on_join,
            "thread.participant_left": self._on_leave,
        }

    def start(self) -> None:
        jobs = [("pastor-hub-queue", self.hub.run_queue), ("pastor-stream", lambda: self.hub.stream(self.on_event)),
                ("pastor-guard", lambda: self.guard.run(self.stop)),
                ("pastor-negotiator", lambda: self.negotiator.run(self.stop)), ("pastor-flush", self._flush),
                ("pastor-heartbeat", self._heartbeat)]
        for name, target in jobs:
            threading.Thread(target=target, name=name, daemon=True).start()

    def close(self) -> None:
        self.stop.set()
        self.hub.poke()
        self.state.flush()

    def _flush(self) -> None:
        while not self.stop.wait(FLUSH_S):
            try:
                self.state.flush()
            except OSError as exc:
                log_event("daemon.flush_failed", error=repr(exc))

    def _heartbeat(self) -> None:
        while not self.stop.wait(HEARTBEAT_S):
            for s in self.state.beating():
                try:
                    self.hub.call_as(s, "/v1/agents/signal", {"signal": "heartbeat"})
                except Refused as exc:
                    log_event("daemon.heartbeat_refused", agent=s.agent, status=exc.status)
                except HubUnreachable as exc:
                    log_event("daemon.heartbeat_failed", error=str(exc))
                    break

    def signal(self, s: Session, *names: str) -> None:
        for name in names:
            self.hub.later(s, "/v1/agents/signal", {"signal": name})

    def settle(self, s: Session) -> None:
        read, spent = self.state.scan(s)
        for e in read:
            self.hub.later(s, "/v1/receipts", receipt_update(e.id, READ))
        for e in spent:
            log_event("daemon.given_up", agent=s.agent, message=e.id, deliveries=e.deliveries)

    def delivered(self, s: Session, entries: List[Entry], via: str) -> None:
        for e in entries:
            self.hub.later(s, "/v1/receipts", receipt_update(e.id, DELIVERED, via))
        log_event("receipt.updated", agent=s.agent, state=DELIVERED, via=via, messages=[e.id for e in entries],
                  attempts=[e.deliveries for e in entries])

    def on_event(self, event: dict) -> None:
        handler = self._events.get(event.get("type", ""))
        if handler:
            handler(event)
        elif str(event.get("type", "")).startswith("decision."):
            self.state.note_decision(event["type"], event.get("data") or {})
            self.negotiator.consider(event)
        if event.get("id"):
            self.state.set_cursor(event["id"])

    def _on_message(self, event: dict) -> None:
        if self.fresh and event.get("at_ms", 0) < self.started_ms - REPLAY_MS:
            return
        try:
            message = parse("message@1", event.get("data"))
        except PastorError as exc:
            log_event("daemon.bad_event", id=event.get("id"), error=exc.message)
            return
        self._sent[message["id"]] = message
        while len(self._sent) > REMEMBERED:
            self._sent.popitem(last=False)

    def _on_receipt(self, event: dict) -> None:
        receipt = event.get("data") or {}
        message = self._sent.get(receipt.get("message"))
        if receipt.get("state") != SENT or message is None:
            return
        if self.state.accept(message, str(receipt.get("recipient", ""))):
            log_event("daemon.received", message=message["id"], sender=message["from"],
                      urgency=message.get("urgency"))

    def _on_thread(self, event: dict) -> None:
        thread = event.get("data") or {}
        for member in thread.get("participants", []):
            self.state.note_thread(thread["id"], member["agent"], member.get("role", "party"))

    def _on_join(self, event: dict) -> None:
        data = event.get("data") or {}
        if event.get("thread") and data.get("agent"):
            self.state.note_thread(event["thread"], data["agent"], data.get("role", "party"))

    def _on_leave(self, event: dict) -> None:
        data = event.get("data") or {}
        if event.get("thread") and data.get("agent"):
            self.state.note_thread(event["thread"], data["agent"], None)

    def caller(self, info: dict) -> Session:
        if info.get("terminal"):
            return self.state.terminal(info.get("cwd") or "")
        live = self.state.live(info.get("harness"))
        wanted = info.get("session")
        if wanted:
            for s in live:
                if wanted in (s.session_id, s.agent):
                    return s
        pid = info.get("pid")
        if isinstance(pid, int) and pid > 1:
            parents: Dict[int, Optional[int]] = {}
            mine = _ancestry(pid, parents)[1:]
            scored = []
            for s in live:
                theirs = set()
                for hook_pid in s.ppids:
                    theirs.update(_ancestry(hook_pid, parents))
                common = [i for i, p in enumerate(mine) if p in theirs]
                if common:
                    scored.append((common[0], -s.seen_ms, s))
            if scored:
                return min(scored, key=lambda t: t[:2])[2]
        cwd = os.path.realpath(info["cwd"]) if info.get("cwd") else None
        near = [s for s in live if cwd and s.cwd and _related(cwd, os.path.realpath(s.cwd))]
        if near:
            return max(near, key=lambda s: s.seen_ms)
        raise PastorError("not_found", "no live Pastor session matches this MCP server",
                          "Pastor learns a session from its hooks. Run any tool in the session, then call this again.")

    def status(self) -> dict:
        with self.state.lock:
            sessions = [{"agent": s.agent, "harness": s.harness, "presence": s.presence, "cwd": s.cwd, "space": s.space,
                         "waiting": s.key in self.state.waiters, "unread": len(self.state.unread_for(s)),
                         "held": self.guard.held(s)}
                        for s in self.state.sessions.values() if s.harness]
            inbox = len(self.state.inbox)
        return {"owner": self.owner, "hub": self.hub.url, "hub_connected": self.hub.connected, "sessions": sessions,
                "inbox": inbox, "queued": self.hub.pending()}

    def session_status(self, s: Session) -> dict:
        with self.state.lock:
            threads = {t: members[s.agent] for t, members in self.state.threads.items() if s.agent in members}
            decisions = [d for d in self.state.decisions.values()
                         if d.get("thread") in threads and str(d.get("phase", "")).split(".")[0] in OPEN_PHASES]
            unread = [{"id": e.id, "from": e.message.get("from"), "act": e.message.get("act"),
                       "thread": e.message.get("thread"),
                       "framed": frame({**e.message, "text": e.message.get("text", "")[:UNREAD_PREVIEW]}, self.owner)}
                      for e in self.state.unread_for(s)]
        return {"agent": s.agent, "owner": s.owner, "space": s.space, "presence": s.presence,
                "hub": "connected" if self.hub.connected else "unreachable", "unread": unread,
                "threads": [{"thread": t, "role": role} for t, role in threads.items()], "decisions": decisions,
                "parts": [{"part": part, "epoch": held.get("epoch")} for part, held in s.claims.items()]}


def _ancestry(pid: int, parents: Dict[int, Optional[int]], depth: int = 4) -> List[int]:
    chain = [pid]
    while len(chain) <= depth:
        current = chain[-1]
        if current not in parents:
            try:
                out = subprocess.run(["ps", "-o", "ppid=", "-p", str(current)], capture_output=True, text=True,
                                     timeout=2).stdout.strip()
                parents[current] = int(out) if out.isdigit() else None
            except (OSError, subprocess.SubprocessError):
                parents[current] = None
        parent = parents[current]
        if not parent or parent <= 1:
            break
        chain.append(parent)
    return chain


def _related(one: str, other: str) -> bool:
    return one == other or one.startswith(other.rstrip("/") + "/") or other.startswith(one.rstrip("/") + "/")
