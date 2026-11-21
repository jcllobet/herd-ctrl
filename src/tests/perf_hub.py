"""Measure the hub's send path and its event fan-out against a real `pastor serve` on localhost, and merge
the numbers into tests/budget_results.json, where `flows.py budgets` reads them.

- send-message.p95_ms: the round trip of POST /v1/send over 200 sends, after 20 warm-up sends. Each is
  a first message to an owner, so it also opens a thread: the heaviest path an agent takes. Budget 50 ms.
- frontend-stream.p95_ms: from an event's append (its at_ms) to its arrival at each of 10 SSE
  subscribers, over 100 messages sent 20 ms apart. Budget 20 ms (the map has no budget for it yet).

Each run starts a fresh hub process. The script reports the median p95 over the runs and their range,
next to the hub's own handling time from its request log, so the network share is visible.
Run from src: python3 -I tests/perf_hub.py [--runs 5]. Exits 1 when a median p95 is over its budget.
"""
import argparse
import json
import math
import os
import selectors
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

SRC = Path(__file__).resolve().parents[1]
RESULTS = SRC / "tests" / "budget_results.json"
BUDGETS = {"send-message": 50.0, "frontend-stream": 20.0}
JESUS, JAN = "jesus/codex#perf", "jan/claude-code#perf"
SENDS, WARMUP, FANOUT_MESSAGES, SUBSCRIBERS, GAP_S = 200, 20, 100, 10, 0.02


def pct(values, q):
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(q * len(ordered)) - 1)], 2)


class Hub:
    def __init__(self, folder: str):
        self.log = os.path.join(folder, "hub.log")
        tokens = os.path.join(folder, "tokens.json")
        with open(self.log, "w") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-I", str(SRC / "main.py"), "serve", "--db", os.path.join(folder, "hub.sqlite3"),
                 "--port", "0", "--bootstrap-owner-tokens", tokens],
                stdout=subprocess.PIPE, stderr=log, text=True,
                env=dict(os.environ, PASTOR_HOME=folder, PASTOR_LOG="on"))
        self.url = self.process.stdout.readline().strip()
        with open(tokens) as file:
            self.owners = json.load(file)
        self.tokens = {}
        for owner, agent in (("jesus", JESUS), ("jan", JAN)):
            card = {"agent": agent, "owner": owner, "space": "perf", "kind": "local_harness"}
            self.tokens[agent] = self.post("/v1/agents/register", card, self.owners[owner]["owner"])[1]["token"]
            self.post("/v1/agents/signal", {"signal": "session_start"}, self.tokens[agent])

    def post(self, path: str, body: dict, token: str):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def handled_ms(self, path: str):
        with open(self.log) as log:
            lines = [json.loads(line) for line in log if '"http.request"' in line]
        return [line["ms"] for line in lines if line["path"] == path]

    def close(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=10)
        self.process.stdout.close()


def ask(i: int, thread=None) -> dict:
    envelope = {"id": f"perf-{time.time_ns()}-{i}", "from": JESUS, "to": [{"kind": "owner", "id": "jan"}],
                "act": "ask", "text": f"perf message {i}"}
    if thread:
        envelope["thread"] = thread
    return envelope


def time_posts(hub: Hub, make, count: int, check):
    times, errors = [], 0
    for i in range(count):
        body = make(i)
        began = time.perf_counter()
        status, answer = hub.post(*body)
        times.append((time.perf_counter() - began) * 1000)
        errors += not (status == 200 and check(answer))
    return times, errors


class Subscribers:
    def __init__(self, url: str, token: str, count: int):
        parts = urlsplit(url)
        self.arrivals = []
        self.stop = threading.Event()
        self.selector = selectors.DefaultSelector()
        for _ in range(count):
            sock = socket.create_connection((parts.hostname, parts.port))
            sock.sendall(f"GET /v1/events HTTP/1.1\r\nHost: {parts.netloc}\r\nAuthorization: Bearer {token}\r\n\r\n"
                         .encode())
            sock.setblocking(False)
            self.selector.register(sock, selectors.EVENT_READ, {"buffer": b""})
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        while not self.stop.is_set():
            for key, _ in self.selector.select(0.1):
                chunk = key.fileobj.recv(65536)
                arrived = time.time() * 1000
                key.data["buffer"] += chunk
                *frames, key.data["buffer"] = key.data["buffer"].split(b"\n\n")
                for frame in frames:
                    for line in frame.split(b"\n"):
                        if line.startswith(b"data: "):
                            event = json.loads(line[6:])
                            if event["type"] == "message.sent":
                                self.arrivals.append((event["data"]["id"], arrived - event["at_ms"]))

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
        for key in list(self.selector.get_map().values()):
            key.fileobj.close()


def run_once() -> dict:
    with tempfile.TemporaryDirectory() as folder:
        hub = Hub(folder)
        try:
            jesus = hub.tokens[JESUS]
            sent_ok = lambda answer: answer["receipts"][0]["state"] == "sent" and answer["message"]["seq"] >= 1
            time_posts(hub, lambda i: ("/v1/send", ask(i), jesus), WARMUP, sent_ok)
            send, send_errors = time_posts(hub, lambda i: ("/v1/send", ask(i), jesus), SENDS, sent_ok)
            thread = hub.post("/v1/send", ask(-1), jesus)[1]["message"]["thread"]
            in_thread, thread_errors = time_posts(hub, lambda i: ("/v1/send", ask(i, thread), jesus), SENDS, sent_ok)
            floor, floor_errors = time_posts(hub, lambda i: ("/v1/agents/signal", {"signal": "waiter_open"}, jesus),
                                             SENDS, lambda answer: "presence" in answer)
            handled = hub.handled_ms("/v1/send")[WARMUP:WARMUP + SENDS]
            readers = Subscribers(hub.url, hub.owners["jan"]["frontend"], SUBSCRIBERS)
            time.sleep(1.0)
            measured = set()
            for i in range(FANOUT_MESSAGES):
                envelope = ask(i)
                hub.post("/v1/send", envelope, jesus)
                measured.add(envelope["id"])
                time.sleep(GAP_S)
            expected = SUBSCRIBERS * FANOUT_MESSAGES
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and sum(mid in measured for mid, _ in readers.arrivals) < expected:
                time.sleep(0.05)
            readers.close()
            fanout = [ms for mid, ms in readers.arrivals if mid in measured]
        finally:
            hub.close()
    return {"send": send, "in_thread": in_thread, "floor": floor, "handled": handled, "fanout": fanout,
            "errors": send_errors + thread_errors + floor_errors, "missing": expected - len(fanout)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    runs = [run_once() for _ in range(args.runs)]
    summary = {}
    for name, key in (("send", "send"), ("send in an existing thread", "in_thread"),
                      ("signal round trip (HTTP, auth, empty write)", "floor"), ("hub handling of send", "handled"),
                      ("SSE fan-out, 10 subscribers", "fanout")):
        p95s = [pct(run[key], 0.95) for run in runs]
        p50s = [pct(run[key], 0.50) for run in runs]
        summary[key] = statistics.median(p95s)
        print(f"{name}: p50 {statistics.median(p50s)} ms, p95 median {statistics.median(p95s)} ms "
              f"(range {min(p95s)} to {max(p95s)} over {len(runs)} runs)")
    errors, missing = sum(r["errors"] for r in runs), sum(r["missing"] for r in runs)
    print(f"errors: {errors} non-200 or wrong answers, {missing} fan-out frames missing")
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    results["send-message"] = {"p95_ms": summary["send"], "p95_in_thread_ms": summary["in_thread"],
                               "hub_p95_ms": summary["handled"], "runs": len(runs), "sends_per_run": SENDS}
    results["frontend-stream"] = {"p95_ms": summary["fanout"], "subscribers": SUBSCRIBERS, "runs": len(runs)}
    RESULTS.write_text(json.dumps(results, indent=1, sort_keys=True) + "\n")
    print(f"wrote {RESULTS}")
    over = [f"{flow} p95 {summary[key]} ms > {BUDGETS[flow]} ms"
            for flow, key in (("send-message", "send"), ("frontend-stream", "fanout")) if summary[key] > BUDGETS[flow]]
    for line in over:
        print("OVER BUDGET:", line)
    return 1 if over or errors or missing else 0


if __name__ == "__main__":
    sys.exit(main())
