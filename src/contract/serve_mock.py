import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

EVENTS = [line for line in (Path(__file__).with_name("mock-events.jsonl")).read_text().splitlines() if line]
MEMBERS = json.loads((Path(__file__).parent / "fixtures" / "network_member@1.json").read_text())["valid"]
RECORDS = json.loads((Path(__file__).parent / "fixtures" / "work_record@1.json").read_text())["valid"]
TASKS = {json.loads(line)["data"]["id"]: json.loads(line)["data"] for line in EVENTS
         if json.loads(line)["type"].startswith("task.") and json.loads(line)["type"] != "task.moved"}
ASKS = {json.loads(line)["data"]["ask"]: json.loads(line)["data"] for line in EVENTS
        if json.loads(line)["type"] == "ask.updated"}
SUGGESTIONS = {json.loads(line)["data"]["id"]: json.loads(line)["data"] for line in EVENTS
               if json.loads(line)["type"] in ("suggestion.created", "suggestion.updated")}
INTENT_FIELDS = ("file", "region", "holder", "task", "state", "note", "since_ms")
LAST_MOVES = {(json.loads(line)["data"]["file"], json.loads(line)["data"]["region"]): json.loads(line)["data"]
              for line in EVENTS if json.loads(line)["type"] in
              ("intent.granted", "intent.parked", "intent.moved", "intent.released", "intent.freed")}
EVENT_SPACE = json.loads(EVENTS[0])["space"]
INTENTS = [{k: data[k] for k in INTENT_FIELDS} for data in LAST_MOVES.values() if data["state"] in ("held", "parked")]
WEEK_MS = 7 * 24 * 60 * 60 * 1000
HANDOFFS = {h["handoff"]: dict(h) for h in json.loads((Path(__file__).parent / "fixtures" / "handoff@1.json").read_text())["valid"]}
NETWORK_SETTINGS = {"token_sharing": "off", "changed_by": None, "changed_ms": None}
SHARING = {"take": "off", "give": "window", "window_s": 120, "repos": "*", "at_once": 1, "daily": 3, "reserve": 0.5,
           "quiet_hours": None, "sessions": "off"}
TAKEOVERS = []
WAKES = {"w_01JDA0MOCK": {"wake": "w_01JDA0MOCK", "agent": "jan/t3#mock", "space": "github.com/jcllobet/pastor-ai",
                          "thread": "t_01JDA0", "reason": "resume", "message": None, "task": "t_01JDA0",
                          "state": "queued", "deliveries": 0, "deadline_ms": 4102444800000}}


def _member(login):
    found = next((m for m in MEMBERS if m["login"] == login), None)
    if found is None:
        found = {"login": login, "state": "invited", "agents": [], "repos": []}
        MEMBERS.append(found)
    return found


def _invite(login):
    _member(login).update(state="invited")
    return {"login": login, "state": "invited", "expires_ms": int(time.time() * 1000) + WEEK_MS}


def _join(login):
    _member(login).update(state="member")
    return {"login": login, "state": "member", "token": "pst_mock_" + login}


def _remove(login):
    member = _member(login)
    agents = [agent["handle"] for agent in member["agents"]]
    member.update(state="removed", agents=[], repos=[])
    return {"login": login, "state": "removed", "agents": agents}


def _access(body):
    _member(body["login"])["repos"] = sorted(body["repos"])
    return {"login": body["login"], "repos": sorted(body["repos"])}


POSTS = {"/v1/network/invite": lambda b: _invite(b["login"]), "/v1/network/join": lambda b: _join(b["login"]),
         "/v1/network/remove": lambda b: _remove(b["login"]), "/v1/network/access": _access}


def _wake(path):
    parts = path.strip("/").split("/")
    wake = WAKES.get(parts[2]) if len(parts) == 4 and parts[:2] == ["v1", "wakes"] else None
    if wake is None:
        return 404, {"error": "not_found", "message": f"no wake {path}", "hint": "Use w_01JDA0MOCK."}
    if parts[3] == "ack" and wake["state"] in ("queued", "handed"):
        wake.update(state="handed", deliveries=wake["deliveries"] + 1)
        return 200, wake
    if parts[3] == "claim" and wake["state"] in ("queued", "handed"):
        wake["state"] = "claimed"
        return 200, wake
    return 409, {"error": "claim_lost", "message": f"wake {wake['wake']} is {wake['state']}", "hint": "Start nothing."}


def _handoff(path, body):
    parts = path.strip("/").split("/")
    found = HANDOFFS.get(parts[2]) if len(parts) == 4 else None
    if found is None or parts[3] not in ("claim", "veto", "approve"):
        return 404, {"error": "not_found", "message": f"no handoff {path}", "hint": "Use h_01JDA0."}
    if found["state"] != "open":
        return 409, {"error": "claim_lost", "message": f"handoff {found['handoff']} is {found['state']}",
                     "hint": "Start nothing."}
    if parts[3] == "veto":
        found.update(state="vetoed", ended=body.get("reason") or "vetoed")
        return 200, found
    if parts[3] == "approve":
        found["opens_ms"] = int(time.time() * 1000)
        return 200, found
    found.update(state="claimed", ended="claim")
    TAKEOVERS.append({"task": found["task"], "repo": found["repo"], "from": found["owner"], "agent": found["agent"],
                      "state": "running", "started_ms": int(time.time() * 1000)})
    task = {**TASKS.get(found["task"], {"id": found["task"]}), "state": "working", "controller": found["agent"]}
    return 200, {"task": task, "claim": "tc_mock", "epoch": 1, "lease_until_ms": 4102444800000,
                 "slice_ends_ms": 4102444800000, "handoff": found["handoff"], "record_seq": found["record_seq"]}


def _suggest(body):
    id = "t_mock_" + str(len(SUGGESTIONS) + 1)
    SUGGESTIONS[id] = {"id": id, "repo": body["repo"], "kind": body["kind"], "title": body["title"], "by": "ana",
                       "state": "suggested", "decided_by": None, "reason": None, "task_state": None,
                       "at_ms": int(time.time() * 1000), "updated_ms": int(time.time() * 1000)}
    return 200, SUGGESTIONS[id]


def _decide(path, body):
    parts = path.strip("/").split("/")
    found = SUGGESTIONS.get(parts[2]) if len(parts) == 4 else None
    moves = {"accept": ("suggested", "accepted"), "decline": ("suggested", "declined"),
             "withdraw": ("suggested", "withdrawn")}
    if found is None or parts[3] not in moves:
        return 404, {"error": "not_found", "message": f"no suggestion {path}", "hint": "Use an id from GET /v1/suggestions."}
    was, to = moves[parts[3]]
    if found["state"] not in (was, to):
        return 409, {"error": "invalid_state", "message": f"suggestion {found['id']} is {found['state']}", "hint": "Read it."}
    reason = body.get("reason") or body.get("note")
    found.update(state=to, decided_by=None if to == "withdrawn" else body.get("by", "jesus"),
                 reason=f"declined by {body.get('by', 'jesus')}: {reason}" if to == "declined" else reason,
                 task_state={"accepted": "ready", "declined": "declined", "withdrawn": "canceled"}[to])
    return 200, found


def _usage(path, body):
    handle = unquote(path.split("/")[3])
    return 200, {"agent": handle, "state": "limited" if body.get("state") == "limited" else "idle",
                 "usage": body.get("state"), "resets_at_ms": body.get("resets_at_ms")}


class Handler(BaseHTTPRequestHandler):
    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/v1/network/settings":
            NETWORK_SETTINGS.update(token_sharing=body["token_sharing"], changed_by=body.get("by", "jesus"),
                                    changed_ms=int(time.time() * 1000))
            self._json(NETWORK_SETTINGS)
        elif self.path == "/v1/network/me/handoffs":
            SHARING.update({k: v for k, v in body.items() if k in SHARING})
            self._json({"login": body.get("by", "jesus"), **SHARING})
        else:
            self.send_error(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path.startswith("/v1/handoffs/"):
            status, payload = _handoff(self.path, body)
            self._json(payload, status)
            return
        if self.path.startswith("/v1/tasks/") and self.path.endswith("/hand-back"):
            task = {**TASKS.get(self.path.split("/")[3], {"id": self.path.split("/")[3]}), "state": "paused"}
            self._json({**task, "paused": {"reason": "handed_back"}})
            return
        if self.path.startswith("/v1/wakes/"):
            status, payload = _wake(self.path)
            self._json(payload, status)
            return
        if self.path.startswith("/v1/agents/") and self.path.endswith("/usage"):
            status, payload = _usage(self.path, body)
            self._json(payload, status)
            return
        if self.path == "/v1/suggestions":
            status, payload = _suggest(body)
            self._json(payload, status)
            return
        if self.path.startswith("/v1/suggestions/"):
            status, payload = _decide(self.path, body)
            self._json(payload, status)
            return
        handler = POSTS.get(self.path)
        if handler is None:
            self.send_error(404)
            return
        self._json(handler(body))

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/v1/wakes/next":
            agent = (parse_qs(url.query).get("agent") or [""])[0]
            self._json(next((w for w in WAKES.values() if w["agent"] == agent and w["state"] == "queued"), None))
            return
        if self.path == "/v1/network":
            self._json(MEMBERS)
            return
        if url.path == "/v1/handoffs/next":
            agent = (parse_qs(url.query).get("agent") or [""])[0]
            self._json(next(({"handoff": h["handoff"], "task": h["task"], "record_seq": h["record_seq"],
                              "deadline_ms": h["deadline_ms"]} for h in HANDOFFS.values()
                             if h["agent"] == agent and h["state"] == "open"), None))
            return
        if url.path == "/v1/network/settings":
            self._json(NETWORK_SETTINGS)
            return
        if url.path == "/v1/network/me/handoffs":
            self._json({"login": "jesus", **SHARING})
            return
        if url.path == "/v1/network/me/takeovers":
            self._json({"takeovers": TAKEOVERS})
            return
        if url.path == "/v1/suggestions":
            query = parse_qs(url.query)
            repo, mine = (query.get("repo") or [""])[0], (query.get("mine") or [""])[0]
            self._json({"suggestions": [s for s in SUGGESTIONS.values() if mine or s["repo"] == repo]})
            return
        if url.path == "/v1/intents":
            repo = (parse_qs(url.query).get("repo") or [""])[0]
            self._json({"intents": [i for i in INTENTS if not repo or EVENT_SPACE == repo]})
            return
        parts = self.path.strip("/").split("/")
        if parts[:2] == ["v1", "asks"] and len(parts) == 3 and parts[2] in ASKS:
            self._json(ASKS[parts[2]])
            return
        if parts[:2] == ["v1", "tasks"] and len(parts) in (3, 4) and parts[2] in TASKS:
            if len(parts) == 3:
                self._json(TASKS[parts[2]])
            elif parts[3] == "records":
                self._json({"records": [r for r in RECORDS if r["task"] == parts[2]]})
            else:
                self.send_error(404)
            return
        if not self.path.startswith("/v1/events"):
            self.send_error(404)
            return
        after = self.headers.get("Last-Event-ID")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        start = 0
        if after:
            ids = [line.split('"id": "', 1)[1].split('"', 1)[0] for line in EVENTS]
            start = ids.index(after) + 1 if after in ids else 0
        try:
            for line in EVENTS[start:]:
                event_id = line.split('"id": "', 1)[1].split('"', 1)[0]
                self.wfile.write(f"id: {event_id}\ndata: {line}\n\n".encode())
                self.wfile.flush()
                time.sleep(self.server.gap)
            while True:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                time.sleep(15)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description="Serve the Pastor mock event feed over SSE and the network routes.")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--gap", type=float, default=0.5, help="seconds between events")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.gap = args.gap
    print(f"http://127.0.0.1:{args.port}/v1/events", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
