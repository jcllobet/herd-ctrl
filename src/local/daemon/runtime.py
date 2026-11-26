import os
import subprocess
import threading
from collections import OrderedDict
from typing import Callable, Dict, List, Optional
from urllib.parse import quote

from contract import parse
from local import adapters
from local.daemon.asked import Asked
from local.daemon.hooks import PID_MAX
from local.daemon.hub import Hub, HubUnreachable, Refused
from local.daemon.model import DELIVERED, READ, Entry, Session, frame, receipt_update
from local.daemon.seams import Guard, Negotiator
from local.daemon.state import OPEN_PHASES, State
from local.daemon.takeover import Takeovers
from local.daemon.work import RESUMED, TAKE, Work
from contract.platform import PastorError, bounded, log_event, now_ms

REPLAY_MS = 10 * 60 * 1000
FLUSH_S = 0.2
HEARTBEAT_S = 20.0
SENT = "sent"
REMEMBERED = 512
UNREAD_PREVIEW = 200
RESUME_FILE = "resume.json"


class Daemon:
    def __init__(self, owner: str, owner_token: str, hub_url: str, home: str, *, linger_s: float = 30.0,
                 wait_s: float = 86400.0, space: Optional[str] = None):
        self.owner, self.home, self.linger_s, self.wait_s = owner, home, linger_s, wait_s
        self.state = State(owner, home)
        self.hub = Hub(hub_url, owner_token, self.state, space)
        self.guard = Guard(self)
        self.negotiator = Negotiator(self.hub, self.state)
        self.work = Work(self)
        self.asked = Asked(self)
        self.takeovers = Takeovers(self)
        self._resuming: set = set()
        self._resume_lock = threading.Lock()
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
            "wake.queued": self._on_wake,
        }

    def start(self) -> None:
        for s in self.state.announce():
            self.signal(s, "session_start")
        jobs = [("pastor-hub-queue", self.hub.run_queue), ("pastor-stream", lambda: self.hub.stream(self.on_event)),
                ("pastor-negotiator", lambda: self.negotiator.run(self.stop)), ("pastor-flush", self._flush),
                ("pastor-work", lambda: self.work.run(self.stop)),
                ("pastor-heartbeat", self._heartbeat)]
        for name, target in jobs:
            threading.Thread(target=target, name=name, daemon=True).start()
        self.takeovers.start()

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
            if not e.message.get("local"):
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
        recipient = str(receipt.get("recipient", ""))
        if not self.state.accept(message, recipient):
            return
        log_event("daemon.received", message=message["id"], sender=message["from"], urgency=message.get("urgency"))
        woken = self._session_of(recipient) if self.state.has_wake(message["id"], recipient) else None
        if woken and not self.state.alive(woken):
            self.start_resume(woken)

    def _session_of(self, agent: str) -> Optional[Session]:
        with self.state.lock:
            mine = [s for s in self.state.sessions.values() if s.agent == agent and s.harness]
        return max(mine, key=lambda s: s.seen_ms) if mine else None

    def _on_wake(self, event: dict) -> None:
        wake = event.get("data") or {}
        taker = self.takeovers.of(str(wake.get("agent", ""))) if wake.get("reason") == "handoff" else None
        if taker is not None:
            self.takeovers.take(taker, wake)
            return
        s = self._session_of(str(wake.get("agent", "")))
        if s is None:
            return
        if wake.get("reason") == "ask":
            self.asked.take(s, wake)
            return
        if wake.get("reason") == "resume":
            self.state.tell(s, wake["wake"], wake["task"], RESUMED.format(task=wake["task"]), wake=wake["wake"])
        elif wake.get("reason") == "handoff":
            self.state.tell(s, wake["wake"], wake["task"], TAKE.format(task=wake["task"]), wake=wake["wake"],
                            handoff=wake["handoff"])
        elif not self.state.note_wake(wake.get("message", ""), s.agent, wake["wake"]):
            return
        log_event("wake.state", agent=s.agent, wake=wake["wake"], activity=s.activity, alive=self.state.alive(s),
                  waiting=s.key in self.state.waiters)
        if not self.state.alive(s):
            self.start_resume(s)

    def listed(self, name: str, cwd: str) -> bool:
        projects = self.state.store.load(name, [])
        here = os.path.realpath(cwd) if cwd else ""
        return any(p == "*" or here == p or here.startswith(p.rstrip("/") + "/") for p in projects if isinstance(p, str))

    def admit(self, s: Session, entries: List[Entry]) -> List[Entry]:
        admitted, gone = [], []
        for e in entries:
            wake = e.message.get("wake")
            if s.limited and not e.message.get("task"):
                continue
            if not wake:
                admitted.append(e)
                continue
            try:
                self.hub.call_as(s, f"/v1/wakes/{wake}/ack", {})
                status, body = self.hub.call_as(s, f"/v1/wakes/{wake}/claim", {})
            except (HubUnreachable, Refused) as exc:
                log_event("wake.unclaimed", agent=s.agent, wake=wake, error=repr(exc))
                continue
            if status != 200 or not body:
                gone.append(e)
                log_event("wake.refused", agent=s.agent, wake=wake, status=status)
            elif not self._woken(s, e):
                gone.append(e)
            else:
                admitted.append(e)
                log_event("resume.woken" if e.message.get("task") else "wake.claimed", agent=s.agent, wake=wake)
        self.state.drop(gone)
        return admitted

    def _woken(self, s: Session, e: Entry) -> bool:
        if e.message.get("handoff"):
            return self.work.took(s, e.message["handoff"], e.message["task"])
        return not e.message.get("task") or self.work.resumed(s, e.message["task"])

    def start_resume(self, s: Session) -> None:
        with self._resume_lock:
            if s.key in self._resuming:
                return
            self._resuming.add(s.key)
        threading.Thread(target=self.resume, args=(s,), name="pastor-resume", daemon=True).start()

    def resume(self, s: Session) -> None:
        try:
            self._resume(s)
        except (HubUnreachable, Refused) as exc:
            log_event("wake.resume_failed", agent=s.agent, error=repr(exc))
        finally:
            with self._resume_lock:
                self._resuming.discard(s.key)

    def _resume(self, s: Session) -> None:
        adapter = adapters.load(s.harness or "")
        if adapter is None or adapter.VERBS.get("resume") != adapters.BUILT:
            return
        if not self.listed(RESUME_FILE, s.cwd):
            log_event("wake.resume_refused", agent=s.agent, cwd=s.cwd, why="resume not allowed for this project")
            return
        if not self.state.due(s, ("interrupt", "normal")):
            return
        self.hub.call_as(s, "/v1/agents/signal", {"signal": "session_start"})
        entries = self.admit(s, self.state.due(s, ("interrupt", "normal")))
        if not entries:
            return
        text = self.state.take(s, entries)
        harness = s.harness or ""
        try:
            turn = adapters.verb(harness, "resume")(adapters.Identity(s.session_id, s.cwd, s.transcript),
                                                    adapters.verb(harness, "wake")(text))
        except OSError as exc:
            self.state.give_back(entries)
            log_event("wake.resume_failed", agent=s.agent, error=repr(exc), messages=[e.id for e in entries])
            return
        log_event("wake.resume", agent=s.agent, pid=turn.pid, messages=[e.id for e in entries])
        self.delivered(s, entries, "resume")
        for event in turn.events:
            signal = adapters.verb(harness, "presence")(event)
            if signal and signal.kind in (adapters.LIMITED, adapters.USAGE):
                self.usage_signal(s, signal)
        log_event("wake.resume_ended", agent=s.agent, pid=turn.pid)

    def usage_signal(self, s: Session, signal: adapters.Signal) -> None:
        if signal.kind == adapters.USAGE:
            self.work.usage(s, signal)
            return
        if signal.kind == adapters.TROUBLE:
            log_event("pause.trouble", agent=s.agent, error=signal.detail)
            self.work.trouble(s, signal.detail or "unknown")
            return
        s.limited = True
        self.hub.later(s, f"/v1/agents/{quote(s.agent, safe='')}/usage",
                       {"state": "limited", "resets_at_ms": signal.resets_at_ms, "source": signal.source})
        log_event("pause.signal", agent=s.agent, reason=signal.reason, resets_at_ms=signal.resets_at_ms,
                  source=signal.source)
        self.work.limited(s, signal.reason, signal.resets_at_ms)

    def at_stop(self, s: Session, event: str) -> None:
        if event == "StopFailure":
            return
        s.trouble_ms = 0
        if s.limited:
            s.limited = False
            self.hub.later(s, f"/v1/agents/{quote(s.agent, safe='')}/usage", {"state": "ok", "source": "turn_ok"})
        self.work.at_stop(s)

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
        pid = bounded(info.get("pid"), 2, PID_MAX)
        if pid:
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
                         "held": [task for task, _ in self.work.held(s)]}
                        for s in self.state.sessions.values() if s.harness]
            inbox = len(self.state.inbox)
        return {"owner": self.owner, "hub": self.hub.url, "hub_connected": self.hub.connected, "sessions": sessions,
                "inbox": inbox, "queued": self.hub.pending(), "parked": self.hub.parked}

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
                "tasks": [{"task": task, "epoch": held.get("epoch")} for task, held in s.claims.items()],
                "board_verbs": adapters.verb(s.harness or "", "board_verbs")() if s.harness else {}}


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
