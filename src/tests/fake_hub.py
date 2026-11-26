import argparse
import json
import os
import signal
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from local.daemon.client import KEY_HEADER
from local.daemon.runtime import Daemon
from local.daemon.server import DaemonServer
from contract.platform import new_id, now_ms


class FakeHub:
    def __init__(self, owners=("jesus", "jan"), port: int = 0, events_path: Optional[str] = None):
        self.cond = threading.Condition()
        self.events_path = events_path
        self.owner_tokens = {owner: f"own-{owner}-{new_id()}" for owner in owners}
        self.agents: Dict[str, str] = {token: owner for owner, token in self.owner_tokens.items()}
        self.cards: Dict[str, dict] = {}
        self.events: List[dict] = []
        self.calls: List[dict] = []
        self.messages: Dict[str, dict] = {}
        self.fail: Dict[str, int] = {}
        self.threads: Dict[str, dict] = {}
        self.stream_headers: List[dict] = []
        self.claimed: Dict[str, str] = {}
        self.deadlines: Dict[str, int] = {}
        self.asks: Dict[str, dict] = {}
        self.intent_denial: Optional[str] = None
        self.generation = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        self.server.daemon_threads = True
        self.server.hub = self
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        with self.cond:
            self.generation += 1
            self.cond.notify_all()
        self.server.shutdown()
        self.server.server_close()

    def tokens_file(self, path: str) -> str:
        with open(path, "w") as out:
            json.dump({o: {"owner": t, "frontend": "x"} for o, t in self.owner_tokens.items()}, out)
        return path

    def push(self, type: str, data: dict, actor: str = "hub", thread: Optional[str] = None, space: str = "demo") -> dict:
        with self.cond:
            last = self.events[-1]["id"] if self.events else None
            event = {"id": new_id(after=last), "space": space, "at_ms": now_ms(), "type": type, "actor": actor,
                     "thread": thread, "data": data}
            self.events.append(event)
            if self.events_path:
                with open(self.events_path, "a") as out:
                    out.write(json.dumps(event) + "\n")
            self.cond.notify_all()
            return event

    def message(self, sender: str, to: List[dict], text: str, urgency: str = "interrupt", act: str = "ask",
                thread: str = "t_demo", message_id: Optional[str] = None, wake_ms: Optional[int] = None) -> dict:
        with self.cond:
            stored = {"id": message_id or new_id(), "space": "demo", "thread": thread, "from": sender, "to": to,
                      "act": act, "text": text, "urgency": urgency, "seq": len(self.messages) + 1, "sent_ms": now_ms()}
            self.messages[stored["id"]] = stored
        self.push("message.sent", stored, actor=sender, thread=thread)
        woken = None
        for recipient in dict.fromkeys(r["id"] for r in to if r["kind"] in ("agent", "owner")):
            if recipient != sender and recipient != sender.split("/")[0]:
                if wake_ms is not None and "/" in recipient:
                    woken = self.wake(recipient, stored["id"], deadline_ms=now_ms() + wake_ms)
                self.push("receipt.updated", {"message": stored["id"], "recipient": recipient, "state": "sent",
                                              "attempts": 0, "updated_ms": now_ms(), "via": None}, thread=thread)
        return {**stored, "wake": woken} if woken else stored

    def wake(self, agent: str, message: str, wake: Optional[str] = None, deadline_ms: Optional[int] = None) -> dict:
        data = {"wake": wake or new_id("w_"), "agent": agent, "space": "demo", "thread": "t_demo", "reason": "message",
                "message": message, "task": None, "state": "queued", "deliveries": 0,
                "deadline_ms": deadline_ms or now_ms() + 60000}
        with self.cond:
            self.deadlines[data["wake"]] = data["deadline_ms"]
        self.push("wake.queued", data, thread="t_demo")
        return data

    def ask(self, agent: str, text: str, wake: Optional[str] = None, ask: Optional[str] = None) -> dict:
        ask = ask or new_id("q_")
        with self.cond:
            self.asks[ask] = {"ask": ask, "space": "demo", "repo": "demo", "asker": "jesus/codex#01a1", "asked": agent,
                              "state": "posted", "thread": "t_ask", "text": text}
        data = {"wake": wake or new_id("w_"), "agent": agent, "space": "demo", "thread": "t_ask", "reason": "ask",
                "message": None, "task": None, "ask": ask, "state": "queued", "deliveries": 0,
                "deadline_ms": now_ms() + 60000}
        self.push("wake.queued", data, thread="t_ask")
        return data

    def drop_streams(self) -> None:
        with self.cond:
            self.generation += 1
            self.cond.notify_all()

    def called(self, path: str, agent: Optional[str] = None) -> List[dict]:
        with self.cond:
            return [c for c in self.calls if c["path"] == path and (agent is None or c["agent"] == agent)]

    def receipts(self, **match) -> List[dict]:
        return [c["body"] for c in self.called("/v1/receipts")
                if all(c["body"].get(k) == v or (k == "agent" and c["agent"] == v) for k, v in match.items())]

    def signals(self, agent: str) -> List[str]:
        return [c["body"]["signal"] for c in self.called("/v1/agents/signal", agent)]

    def wait_for(self, predicate: Callable[[], Any], timeout: float = 5.0) -> Any:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        raise AssertionError("condition not met within %.1fs" % timeout)

    def answer(self, path: str, agent: str, body: Any) -> Any:
        if path == "/v1/agents/register":
            token = f"agt-{new_id()}"
            with self.cond:
                self.agents[token] = body["agent"]
                self.cards[body["agent"]] = body
            self.push("agent.joined", body, actor=body["agent"])
            return {**body, "token": token}
        if path == "/v1/agents/signal":
            return {"presence": "idle"}
        if path == "/v1/send":
            if body["id"] in self.messages:
                return {"message": self.messages[body["id"]], "receipts": []}
            stored = self.message(body["from"], body["to"], body["text"], body.get("urgency", "normal"),
                                  body["act"], body.get("thread") or f"t_{body['id']}", body["id"])
            stored.update({k: body[k] for k in ("in_reply_to",) if body.get(k)})
            return {"message": stored, "receipts": [{"message": stored["id"], "recipient": r["id"], "state": "sent",
                                                     "attempts": 0, "updated_ms": now_ms()} for r in body["to"]]}
        if path == "/v1/receipts":
            receipt = {"message": body["message"], "recipient": agent, "state": body["state"], "attempts": 1,
                       "updated_ms": now_ms(), "via": body.get("via")}
            self.push("receipt.updated", receipt, actor=agent)
            return receipt
        if path == "/v1/inbox":
            return {"messages": [m for m in self.messages.values()
                                 if any(r.get("id") == agent for r in m["to"])]}
        if path == "/v1/threads/show" and body.get("thread") in self.threads:
            return self.threads[body["thread"]]
        if path.startswith("/v1/wakes/"):
            wake = path.split("/")[3]
            if path.endswith("/ack"):
                return {"wake": wake, "state": "handed"}
            with self.cond:
                if now_ms() >= self.deadlines.get(wake, now_ms() + 1):
                    return None
                if wake in self.claimed:
                    return 409, {"error": "claim_lost", "message": f"wake {wake} is already claimed", "hint": None}
                self.claimed[wake] = agent
            return {"wake": wake, "state": "claimed"}
        if path == "/v1/intents/request":
            if self.intent_denial:
                return {"granted": False, "reason": self.intent_denial, "holder": {"task": "t_held", "agent": "jesus/a"}}
            return {"granted": True, "landed": {}}
        if path.startswith("/v1/tasks/") and path.endswith("/claim"):
            return {"task": {"id": path.split("/")[3], "state": "working"}, "claim": "clm-secret", "epoch": 1}
        return {"ok": True}


class LocalDaemon:
    def __init__(self, hub_url: str, token: str, owner: str = "jan", home: Optional[str] = None,
                 linger_s: float = 1.0, space: str = "demo"):
        self._folder = None if home else tempfile.TemporaryDirectory()
        self.home = home or self._folder.name
        self.closed = False
        self.daemon = Daemon(owner, token, hub_url, self.home, linger_s=linger_s, space=space)
        self.server = DaemonServer(self.daemon, 0)
        self.url = self.server.url
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.daemon.start()

    def hook(self, route: str, body: Optional[dict] = None, harness: str = "claude-code", method: str = "POST",
             timeout: float = 10.0, **query) -> Any:
        params = urlencode({"harness": harness, **query})
        data = None if method == "GET" else json.dumps(body or {}).encode()
        request = urllib.request.Request(f"{self.url}{route}?{params}", data=data, method=method,
                                         headers={"Content-Type": "application/json", KEY_HEADER: self.server.key})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode()
        return raw if route == "/hook/wait" else json.loads(raw)

    def local(self, tool: str, arguments: dict, caller: dict) -> Any:
        request = urllib.request.Request(f"{self.url}/local/{tool}", method="POST",
                                         data=json.dumps({"caller": caller, "arguments": arguments}).encode(),
                                         headers={"Content-Type": "application/json", KEY_HEADER: self.server.key})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            finally:
                exc.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.daemon.close()
        self.server.shutdown()
        self.server.server_close()
        if self._folder:
            self._folder.cleanup()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def _json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _caller(self) -> Optional[str]:
        token = self.headers.get("Authorization", "")[len("Bearer "):]
        return self.server.hub.agents.get(token)

    def do_POST(self) -> None:
        hub = self.server.hub
        url = urlsplit(self.path)
        path = url.path
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if path == "/fake/push":
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            to = query.get("to", "")
            recipient = {"kind": "agent" if "/" in to else "owner", "id": to}
            return self._json(200, hub.message(query.get("from", "jesus/codex#01a1"), [recipient], raw.decode(),
                                               query.get("urgency", "interrupt"), query.get("act", "ask")))
        body = json.loads(raw or b"{}")
        agent = self._caller()
        if agent is None:
            return self._json(401, {"error": "unauthorized", "message": "unknown token", "hint": None})
        with hub.cond:
            hub.calls.append({"path": path, "agent": agent, "body": body, "at": time.monotonic()})
            hub.cond.notify_all()
            failing = hub.fail.get(path)
        if failing:
            return self._json(failing, {"error": "not_built" if failing == 501 else "database_error",
                                        "message": "failing on purpose", "hint": None})
        answer = hub.answer(path, agent, body)
        self._json(*(answer if isinstance(answer, tuple) else (200, answer)))

    def do_GET(self) -> None:
        hub = self.server.hub
        path = urlsplit(self.path).path
        if path.startswith("/v1/asks/") and path.split("/")[3] in hub.asks and self._caller() is not None:
            return self._json(200, hub.asks[path.split("/")[3]])
        if path == "/v1/network" and self._caller() is not None:
            return self._json(200, {"members": []})
        if path != "/v1/events" or self._caller() is None:
            return self._json(404, {"error": "not_found", "message": "", "hint": None})
        with hub.cond:
            hub.stream_headers.append({k.lower(): v for k, v in self.headers.items()})
            generation = hub.generation
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        after = self.headers.get("Last-Event-ID") or ""
        try:
            self.wfile.write(b": ping\n\n")
            self.wfile.flush()
            while True:
                with hub.cond:
                    fresh = [e for e in hub.events if e["id"] > after]
                    if not fresh:
                        hub.cond.wait(0.5)
                    if hub.generation != generation:
                        return
                for event in fresh:
                    self.wfile.write(f"id: {event['id']}\ndata: {json.dumps(event)}\n\n".encode())
                    after = event["id"]
                self.wfile.flush()
        except OSError:
            return
        finally:
            self.close_connection = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the fake hub for live harness checks.")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--tokens", required=True, help="write the owner tokens here")
    parser.add_argument("--events", required=True, help="append every event here, one JSON per line")
    args = parser.parse_args()
    hub = FakeHub(port=args.port, events_path=args.events)
    hub.tokens_file(args.tokens)
    print(hub.url, flush=True)
    signal.signal(signal.SIGTERM, lambda *_: hub.close())
    hub._thread.join()


if __name__ == "__main__":
    main()
