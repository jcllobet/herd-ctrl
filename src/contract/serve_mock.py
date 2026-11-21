import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EVENTS = [line for line in (Path(__file__).with_name("mock-events.jsonl")).read_text().splitlines() if line]
MEMBERS = json.loads((Path(__file__).parent / "fixtures" / "network_member@1.json").read_text())["valid"]
RECORDS = json.loads((Path(__file__).parent / "fixtures" / "work_record@1.json").read_text())["valid"]
TASKS = {json.loads(line)["data"]["id"]: json.loads(line)["data"] for line in EVENTS
         if json.loads(line)["type"].startswith("task.")}
WEEK_MS = 7 * 24 * 60 * 60 * 1000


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


class Handler(BaseHTTPRequestHandler):
    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        handler = POSTS.get(self.path)
        if handler is None:
            self.send_error(404)
            return
        self._json(handler(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")))

    def do_GET(self):
        if self.path == "/v1/network":
            self._json(MEMBERS)
            return
        parts = self.path.strip("/").split("/")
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
