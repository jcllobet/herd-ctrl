import http.client
import json
import os
import subprocess
import threading
import urllib.request
from collections import deque
from typing import Any, Callable, Dict, Iterator, Optional, Tuple
from urllib.error import HTTPError, URLError

from local.daemon.model import Session, normalize_remote
from local.daemon.snapshot import toplevel
from local.daemon.state import State
from contract.platform import log_event, now_ms

TIMEOUT_S = 5.0
STREAM_READ_S = 45.0
MAX_BACKOFF_S = 10.0
NOT_BUILT_PAUSE_MS = 30_000
MAX_QUEUED = 2000
JOB_TRIES = 3
SENT, RETRY, PARK = "sent", "retry", "park"
USER_AGENT = "pastor-daemon/0.1"


class HubUnreachable(Exception):
    pass


class Refused(Exception):
    def __init__(self, status: int, payload: Any):
        super().__init__(f"hub refused with {status}")
        self.status, self.payload = status, payload


def _request(url: str, token: str, body: Optional[dict] = None, headers: Optional[dict] = None) -> urllib.request.Request:
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     method="GET" if body is None else "POST", headers=headers or {})
    if body is not None:
        request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


def call(url: str, path: str, body: Optional[dict], token: str, timeout: float = TIMEOUT_S) -> Tuple[int, Any]:
    try:
        with urllib.request.urlopen(_request(url + path, token, body), timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except HTTPError as exc:
        try:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw else None
        except (ValueError, OSError):
            return exc.code, None
        finally:
            exc.close()
    except (URLError, OSError, ValueError, http.client.HTTPException) as exc:
        raise HubUnreachable(str(exc)) from None


def space_of(cwd: str) -> Optional[str]:
    if not cwd:
        return None
    try:
        out = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True,
                             timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    url = out.stdout.strip()
    if out.returncode != 0 or not url:
        return None
    return normalize_remote(url) or _local_name(url)


def _local_name(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return "local/" + (name[:-4] if name.endswith(".git") else name)


class Hub:
    def __init__(self, url: str, owner_token: str, state: State, space: Optional[str] = None):
        self.url, self._owner_token, self.state, self.fixed_space = url.rstrip("/"), owner_token, state, space
        self.connected = False
        self._register_lock = threading.Lock()
        self._jobs: deque = deque(state.store.load("outbox.json", []))
        self._wake = threading.Condition()
        self._paused: Dict[str, int] = {}
        self._revived: Optional[set] = None
        self.parked = 0
        self.stop = threading.Event()

    def space_at(self, folder: str) -> str:
        if self.fixed_space:
            return self.fixed_space
        return space_of(folder) or "local/" + (folder.rstrip("/").rsplit("/", 1)[-1] or "unknown")

    def place(self, s: Session) -> None:
        if s.space is None:
            top = toplevel(s.cwd) if s.cwd else None
            s.root = os.path.realpath(top) if top else None
            s.space = self.space_at(s.root or s.cwd)

    def token_for(self, s: Session) -> str:
        with self._register_lock:
            self.place(s)
            if s.token and s.registered_space == s.space:
                return s.token
            status, body = call(self.url, "/v1/agents/register", s.card(), self._owner_token)
            if status == 200 and isinstance(body, dict) and body.get("token"):
                s.token, s.registered_space = body["token"], s.space
                log_event("daemon.registered", agent=s.agent, space=s.space)
                return s.token
            if status >= 500 and status != 501:
                raise HubUnreachable(f"register answered {status}")
            raise Refused(status, body)

    def call_as(self, s: Session, path: str, body: Optional[dict] = None,
                timeout: float = TIMEOUT_S) -> Tuple[int, Any]:
        status, payload = call(self.url, path, body, self.token_for(s), timeout)
        if status == 401:
            s.token = None
            status, payload = call(self.url, path, body, self.token_for(s), timeout)
        return status, payload

    def later(self, s: Session, path: str, body: dict, keep: bool = False) -> None:
        if not keep and self._paused.get(path, 0) > now_ms():
            return
        job = {"session": s.key, "card": s.card(), "path": path, "body": body, "keep": keep}
        with self._wake:
            if len(self._jobs) >= MAX_QUEUED:
                dropped = next((j for j in self._jobs if not j["keep"]), None)
                if dropped is not None:
                    self._jobs.remove(dropped)
            self._jobs.append(job)
            if keep:
                self._save()
            self._wake.notify()

    def pending(self) -> int:
        with self._wake:
            return len(self._jobs)

    def poke(self) -> None:
        with self._wake:
            self._wake.notify()

    def _save(self) -> None:
        self.state.store.save("outbox.json", [j for j in self._jobs if j["keep"]])

    def run_queue(self) -> None:
        backoff = 0.5
        while not self.stop.is_set():
            with self._wake:
                while not self._jobs and not self.stop.is_set():
                    self._revived = None
                    self._wake.wait(1.0)
                if self.stop.is_set():
                    return
                job = self._jobs[0]
            outcome = self._send(job)
            if outcome == RETRY:
                with self._wake:
                    self._wake.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
                continue
            backoff = 0.5
            with self._wake:
                if self._jobs and self._jobs[0] is job:
                    self._jobs.popleft()
                if outcome == PARK:
                    self.parked += 1
                if job["keep"]:
                    self._save()

    def _send(self, job: dict) -> str:
        s = self._session(job)
        try:
            if self._revived is not None and s.key not in self._revived:
                self.call_as(s, "/v1/agents/signal", {"signal": "heartbeat"})
                self._revived.add(s.key)
            status, payload = self.call_as(s, job["path"], job["body"])
        except HubUnreachable:
            self._revived = set()
            return RETRY
        except Refused as refused:
            log_event("daemon.dropped", path="/v1/agents/register", status=refused.status, agent=s.agent,
                      error=_error(refused.payload))
            return SENT
        except Exception as exc:
            log_event("daemon.dropped", path=job["path"], agent=s.agent, error=repr(exc))
            return SENT
        if status < 300:
            return SENT
        if status >= 500 and status != 501:
            self._revived = set()
            if not self._healthy():
                return RETRY
            job["tries"] = job.get("tries", 0) + 1
            if job["tries"] < JOB_TRIES:
                return RETRY
            log_event("daemon.parked", path=job["path"], status=status, agent=s.agent, tries=job["tries"],
                      error=_error(payload))
            return PARK
        if status == 501:
            self._paused[job["path"]] = now_ms() + NOT_BUILT_PAUSE_MS
        log_event("daemon.dropped", path=job["path"], status=status, agent=s.agent, error=_error(payload))
        return SENT

    def _healthy(self) -> bool:
        try:
            status, _ = call(self.url, "/v1/network", None, self._owner_token)
        except HubUnreachable:
            return False
        return status < 300

    def _session(self, job: dict) -> Session:
        with self.state.lock:
            s = self.state.sessions.get(job["session"])
            if s is None:
                card = job["card"]
                harness = card.get("harness")
                s = self.state.sessions[job["session"]] = Session(
                    key=job["session"], agent=card["agent"], owner=card["owner"], harness=harness,
                    session_id=job["session"].split(":", 1)[-1], space=card.get("space"))
            return s

    def stream(self, on_event: Callable[[dict], None]) -> None:
        backoff = 0.5
        while not self.stop.is_set():
            headers = {"Accept": "text/event-stream"}
            if self.state.cursor:
                headers["Last-Event-ID"] = self.state.cursor
            try:
                with urllib.request.urlopen(_request(self.url + "/v1/events", self._owner_token, headers=headers),
                                            timeout=STREAM_READ_S) as response:
                    self.connected, backoff = True, 0.5
                    log_event("daemon.stream", stream="connected")
                    self.poke()
                    for event in _events(response):
                        try:
                            on_event(event)
                        except Exception as exc:
                            log_event("daemon.event_failed", id=event.get("id"), type=event.get("type"), error=repr(exc))
                        if self.stop.is_set():
                            return
            except (URLError, OSError, ValueError, http.client.HTTPException) as exc:
                log_event("daemon.stream", stream="disconnected", error=str(exc)[:200])
            self.connected = False
            self.stop.wait(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)


def _events(response) -> Iterator[dict]:
    data = None
    for raw in response:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line.startswith("data: "):
            data = line[6:]
        elif line == "" and data is not None:
            yield json.loads(data)
            data = None


def _error(payload: Any) -> Optional[str]:
    return payload.get("error") if isinstance(payload, dict) else None

