import json
import os
import re
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from local.adapters import Identity
from local.daemon.model import TRANSCRIPT_TAIL, Entry, Session, agent_id, frame, presence_step
from contract.platform import log_event, now_ms, read_regular

LIVE_MS = 30 * 60 * 1000
SCAN_CAP = 1024 * 1024
WAKES_AHEAD = 512
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
OPEN_PHASES = ("open", "context", "resolving", "escalated")
PHASE_AFTER = {"decision.made": "agreed", "decision.vetoed": "vetoed", "decision.closed": "closed",
               "decision.timed_out": "timed_out"}


class Waiter:
    def __init__(self, session_key: str, alive: Callable[[], bool]):
        self.session_key, self.alive = session_key, alive
        self.released = False


class Store:
    def __init__(self, home: str):
        self.home = home
        os.makedirs(home, mode=0o700, exist_ok=True)

    def load(self, name: str, default):
        try:
            with open(os.path.join(self.home, name), encoding="utf-8") as file:
                return json.load(file)
        except (OSError, ValueError):
            return default

    def save(self, name: str, value) -> None:
        path = os.path.join(self.home, name)
        temporary = f"{path}.{os.getpid()}.tmp"
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False)
        os.replace(temporary, path)


class State:
    def __init__(self, owner: str, home: str):
        self.owner = owner
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.sessions: Dict[str, Session] = {}
        self.waiters: Dict[str, Waiter] = {}
        self.store = Store(home)
        self._dirty = threading.Event()
        self._saving = threading.Lock()
        saved = self.store.load("state.json", {})
        self.cursor: Optional[str] = saved.get("cursor")
        self.threads: Dict[str, Dict[str, str]] = saved.get("threads", {})
        self.decisions: Dict[str, dict] = saved.get("decisions", {})
        self.claims: Dict[str, Dict[str, dict]] = saved.get("claims", {})
        for item in saved.get("sessions", []):
            if item.get("harness"):
                self.sessions[item["key"]] = Session(
                    key=item["key"], agent=item["agent"], owner=owner, harness=item["harness"],
                    session_id=item.get("session_id", ""), cwd=item.get("cwd", ""), transcript=item.get("transcript", ""),
                    offset=_size(item.get("transcript", "")), activity=item.get("activity", "offline"),
                    seen_ms=item.get("seen_ms", 0), ppids=set(item.get("ppids", [])), space=item.get("space"),
                    root=item.get("root"), claims=self.claims.setdefault(item["agent"], {}), announced=False,
                    takeover=item.get("takeover"))
        self._ahead: Dict[str, str] = {}
        self.inbox: Dict[str, Entry] = {}
        for item in self.store.load("inbox.json", []):
            entry = Entry(item["message"], item.get("recipient"), item.get("deliveries", 0), item.get("last_ms", 0))
            self.inbox[item.get("key") or _key(entry.id, entry.recipient)] = entry

    def session(self, harness: str, identity: Identity, ppid: Optional[int] = None) -> Session:
        sid = identity.session_id
        if not SESSION_ID.match(sid):
            raise LookupError("the hook input has no session_id Pastor can use")
        key = f"{harness}:{sid}"
        with self.lock:
            s = self.sessions.get(key) or next((t for t in self.sessions.values()
                                                if t.takeover and t.session_id == sid and t.harness == harness), None)
            if s is None:
                agent = agent_id(self.owner, harness, sid)
                s = self.sessions[key] = Session(key=key, agent=agent, owner=self.owner, harness=harness,
                                                 session_id=sid, claims=self.claims.setdefault(agent, {}))
                self._dirty.set()
            if identity.cwd and not s.takeover:
                s.cwd = identity.cwd
            if identity.transcript and identity.transcript != s.transcript:
                s.transcript, s.offset, s.tail = identity.transcript, _size(identity.transcript), b""
            if ppid and len(s.ppids) < 16:
                s.ppids.add(ppid)
            s.seen_ms = now_ms()
            return s

    def terminal(self, cwd: str) -> Session:
        with self.lock:
            s = self.sessions.get("cli")
            if s is None:
                s = self.sessions["cli"] = Session(key="cli", agent=f"{self.owner}/cli", owner=self.owner, harness=None,
                                                   claims=self.claims.setdefault(f"{self.owner}/cli", {}))
            s.cwd, s.seen_ms, s.activity = cwd, now_ms(), "idle"
            return s

    def step(self, s: Session, event: str) -> List[str]:
        with self.lock:
            s.activity, s.tools, signals = presence_step(s.activity if s.announced else "offline", s.tools, event)
            s.announced = True
            self._dirty.set()
            if event == "end":
                self._release(s.key)
            self.changed.notify_all()
            return signals

    def live(self, harness: Optional[str] = None) -> List[Session]:
        cutoff = now_ms() - LIVE_MS
        with self.lock:
            return [s for s in self.sessions.values() if s.harness and s.activity != "offline" and s.seen_ms >= cutoff
                    and (harness is None or s.harness == harness)]

    def alive(self, s: Session) -> bool:
        if s.activity == "offline":
            return False
        if s.ppids:
            return any(_running(pid) for pid in list(s.ppids))
        return s.seen_ms >= now_ms() - LIVE_MS

    def beating(self) -> List[Session]:
        with self.lock:
            sessions = [s for s in self.sessions.values() if s.harness]
        return [s for s in sessions if s.takeover or self.alive(s)]

    def announce(self) -> List[Session]:
        with self.lock:
            restored = [s for s in self.sessions.values()
                        if s.harness and not s.announced and (s.takeover or self.alive(s))]
            for s in restored:
                s.announced = True
            return restored

    def with_claims(self) -> List[Session]:
        with self.lock:
            return [s for s in self.sessions.values() if s.harness and s.claims]

    def tell(self, s: Session, id: str, task: str, text: str, not_before_ms: int = 0, wake: Optional[str] = None,
             handoff: Optional[str] = None) -> None:
        message = {"id": id, "from": "hub", "thread": task, "act": "system", "urgency": "interrupt", "text": text,
                   "local": True, "task": task, "not_before_ms": not_before_ms}
        if wake:
            message["wake"] = wake
        if handoff:
            message["handoff"] = handoff
        with self.lock:
            self.inbox[_key(id, s.agent)] = Entry(message, s.agent)
            self._dirty.set()
            self.changed.notify_all()

    def note_wake(self, message_id: str, agent: str, wake: str) -> bool:
        with self.lock:
            entry = self.inbox.get(_key(message_id, agent))
            if entry is None:
                self._ahead[_key(message_id, agent)] = wake
                while len(self._ahead) > WAKES_AHEAD:
                    self._ahead.pop(next(iter(self._ahead)))
                return False
            entry.message["wake"] = wake
            self._dirty.set()
            return True

    def has_wake(self, message_id: str, agent: str) -> bool:
        with self.lock:
            entry = self.inbox.get(_key(message_id, agent))
            return bool(entry and entry.message.get("wake"))

    def drop(self, entries: List[Entry]) -> None:
        with self.lock:
            self._drop(entries)

    def accept(self, message: dict, recipient: str) -> bool:
        if recipient == self.owner:
            taker: Optional[str] = None
        elif recipient.startswith(self.owner + "/"):
            taker = recipient
        else:
            return False
        key = _key(message["id"], taker)
        with self.lock:
            if key in self.inbox:
                return False
            wake = self._ahead.pop(key, None)
            self.inbox[key] = Entry({**message, "wake": wake} if wake else message, taker)
            self._dirty.set()
            self.changed.notify_all()
            return True

    def due(self, s: Session, urgencies: Iterable[str]) -> List[Entry]:
        now = now_ms()
        with self.lock:
            return [e for e in self.inbox.values()
                    if e.message.get("urgency", "normal") in urgencies and self._fits(s, e)
                    and e.message.get("not_before_ms", 0) <= now
                    and (e.deliveries == 0 or (s.offset >= _size(s.transcript) and e.due(now)))]

    def _fits(self, s: Session, e: Entry) -> bool:
        if e.recipient is not None:
            return e.recipient == s.agent
        if s.harness is None:
            return False
        space = e.message.get("space")
        if not space or s.space == space:
            return True
        return not any(other.space == space for other in self.live() if other is not s)

    def take(self, s: Session, entries: List[Entry]) -> str:
        now = now_ms()
        with self.lock:
            if not any(e.recipient == s.agent and e.deliveries for e in self.inbox.values()):
                s.offset, s.tail = _size(s.transcript), b""
            for e in entries:
                e.recipient, e.deliveries, e.last_ms = s.agent, e.deliveries + 1, now
            self._dirty.set()
            return "\n\n".join(frame(e.message, self.owner, repeat=e.deliveries > 1) for e in entries)

    def give_back(self, entries: List[Entry]) -> None:
        with self.lock:
            for e in entries:
                e.deliveries = max(0, e.deliveries - 1)
            self._dirty.set()
            self.changed.notify_all()

    def scan(self, s: Session) -> Tuple[List[Entry], List[Entry]]:
        with self.lock:
            unread = [e for e in self.inbox.values() if e.recipient == s.agent and e.deliveries]
            path, offset, tail = s.transcript, s.offset, s.tail
        if not unread:
            return [], []
        data = read_regular(path, SCAN_CAP, start=offset) if path else b""
        with self.lock:
            if s.offset == offset:
                s.offset, s.tail = offset + len(data), (tail + data)[-TRANSCRIPT_TAIL:]
            seen = tail + data
            caught_up = s.offset >= _size(path)
            now = now_ms()
            read = [e for e in unread if e.id.encode() in seen]
            spent = [e for e in unread if e not in read and caught_up and e.spent(now)]
            self._drop(read + spent)
        if read:
            log_event("receipt.read", agent=s.agent, messages=[e.id for e in read])
        return read, spent

    def mark_read(self, s: Session, message_ids: Iterable[str]) -> List[Entry]:
        ids = set(message_ids)
        with self.lock:
            gone = [e for e in self.inbox.values() if e.id in ids and e.recipient in (s.agent, None)]
            self._drop(gone)
            return gone

    def unread_for(self, s: Session) -> List[Entry]:
        with self.lock:
            return [e for e in self.inbox.values() if e.recipient == s.agent or (e.recipient is None and self._fits(s, e))]

    def _drop(self, entries: List[Entry]) -> None:
        if entries:
            gone = {id(e) for e in entries}
            self.inbox = {key: e for key, e in self.inbox.items() if id(e) not in gone}
            self._dirty.set()

    def open_waiter(self, s: Session, alive: Callable[[], bool]) -> Waiter:
        with self.lock:
            self._release(s.key)
            waiter = self.waiters[s.key] = Waiter(s.key, alive)
            return waiter

    def close_waiter(self, waiter: Waiter) -> None:
        with self.lock:
            if self.waiters.get(waiter.session_key) is waiter:
                del self.waiters[waiter.session_key]
            waiter.released = True

    def _release(self, key: str) -> None:
        old = self.waiters.pop(key, None)
        if old:
            old.released = True
            self.changed.notify_all()

    def wait(self, waiter: Waiter, s: Session, deadline: float) -> List[Entry]:
        with self.changed:
            while not waiter.released and time.monotonic() < deadline and waiter.alive():
                if s.activity == "idle":
                    entries = self.due(s, ("interrupt", "normal"))
                    if entries:
                        return entries
                self.changed.wait(min(0.25, max(0.0, deadline - time.monotonic())))
        return []

    def note_thread(self, thread: str, agent: str, role: Optional[str]) -> None:
        with self.lock:
            members = self.threads.setdefault(thread, {})
            if role is None:
                members.pop(agent, None)
            else:
                members[agent] = role
            self._dirty.set()

    def note_decision(self, kind: str, data: dict) -> None:
        with self.lock:
            if "phase" in data and "id" in data:
                self.decisions[data["id"]] = {k: data.get(k) for k in ("id", "thread", "question", "mode", "phase")}
            elif kind in PHASE_AFTER and data.get("decision") in self.decisions:
                self.decisions[data["decision"]]["phase"] = PHASE_AFTER[kind]
            self._dirty.set()

    def keep_claim(self, s: Session, task: str, held: Optional[dict]) -> None:
        with self.lock:
            if held is None:
                s.claims.pop(task, None)
            else:
                s.claims[task] = held
            self._dirty.set()

    def set_cursor(self, cursor: str) -> None:
        with self.lock:
            self.cursor = cursor
            self._dirty.set()

    def flush(self) -> None:
        with self._saving:
            if not self._dirty.is_set():
                return
            with self.lock:
                self._dirty.clear()
                inbox = [{"key": key, **e.as_json()} for key, e in self.inbox.items()]
                saved = {"cursor": self.cursor, "threads": self.threads, "decisions": self.decisions,
                         "claims": {agent: held for agent, held in self.claims.items() if held},
                         "sessions": [s.saved() for s in self.sessions.values() if s.harness]}
                saved = json.loads(json.dumps(saved))
            self.store.save("inbox.json", inbox)
            self.store.save("state.json", saved)


def _key(message_id: str, recipient: Optional[str]) -> str:
    return f"{message_id}|{recipient or ''}"


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return pid > 1


def _size(path: str) -> int:
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0
