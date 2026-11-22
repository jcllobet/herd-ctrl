import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PASTOR_LOG", "off")

from boardlink import Board
from contract.platform import now_ms
from hub import delivery, events, network, registry
from hub.api import create_server
from hub.db import open_db, transaction
from hub.registry import register_agent
from tests.board_serve import any_board, free_ports, port_range

MEMBERS, REPOS, BUDGET_MS, STREAMS = 50, 200, 5.0, 20
REPO = "github.com/perf/repo0"
SENDER, RECIPIENT = "m0/claude-code#perf", "m1/claude-code#perf"


def pct(samples, q):
    ordered = sorted(samples)
    return ordered[max(0, -(-len(ordered) * q // 100) - 1)]


def post(url, path, body, token):
    request = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read())


def seed(db):
    owners = []
    with transaction(db) as tx:
        for i in range(MEMBERS):
            login = f"m{i}"
            owners.append(register_agent(tx, {"agent": login, "owner": login, "kind": "human"}, "owner"))
            network.found(tx, login)
            repos = [f"github.com/perf/repo{(i + r) % (REPOS * 2)}" for r in range(REPOS)]
            network.set_repos(tx, login, repos + [REPO], "perf")
        agents = [register_agent(tx, {"agent": agent, "owner": agent.split("/")[0], "space": REPO,
                                      "kind": "local_harness"}, "agent") for agent in (SENDER, RECIPIENT)]
    return agents, owners


def check_only(db, rounds):
    samples = []
    with transaction(db, write=False) as tx:
        for _ in range(rounds):
            began = time.perf_counter()
            assert delivery._refusal(tx, SENDER, RECIPIENT, REPO) is None
            samples.append((time.perf_counter() - began) * 1000)
    return samples


def stream_check(db, rounds):
    caller = registry.Caller(RECIPIENT, "m1", "agent", REPO)
    event = {"type": "message.sent", "space": REPO, "data": {"from": SENDER, "sent_ms": now_ms()}}
    samples = []
    with transaction(db, write=False) as tx:
        for _ in range(rounds):
            began = time.perf_counter()
            assert delivery.may_stream(tx, caller, event)
            samples.append((time.perf_counter() - began) * 1000)
    return samples


def open_streams(url, tokens, last, opened, arrived, stop):
    def read(token):
        request = urllib.request.Request(url + "/v1/events", headers={"Authorization": f"Bearer {token}",
                                                                      "Last-Event-ID": last})
        with urllib.request.urlopen(request, timeout=30) as response:
            opened.release()
            for line in response:
                if stop.is_set():
                    return
                if line.startswith(b"data: "):
                    event = json.loads(line[6:])
                    if event["type"] == "message.sent":
                        arrived(event["data"]["id"])

    threads = [threading.Thread(target=read, args=(token,), daemon=True) for token in tokens]
    for thread in threads:
        thread.start()
    return threads


def streamed_checks(db, url, sender, owners, rounds):
    cpu_per_event, arrivals, began, checking = [], {}, {}, [True]
    done = [threading.Event() for _ in range(rounds)]
    lock = threading.Lock()
    original = events.stream

    def timed(db, space, after, ping_s, stop, visible):
        def measured(tx, batch):
            if not checking[0]:
                return batch
            began_cpu = time.thread_time()
            shown = visible(tx, batch)
            if batch:
                cpu_per_event.append((time.thread_time() - began_cpu) * 1000 / len(batch))
            return shown
        return original(db, space, after, ping_s, stop, measured)

    def arrived(message):
        n = int(message.split("-")[1])
        with lock:
            arrivals.setdefault(n, []).append(time.perf_counter())
            if len(arrivals[n]) == STREAMS:
                done[n].set()

    events.stream = timed
    opened, stop = threading.Semaphore(0), threading.Event()
    try:
        with transaction(db, write=False) as tx:
            last = tx.execute("SELECT max(id) FROM events").fetchone()[0]
        threads = open_streams(url, owners[:STREAMS], last, opened, arrived, stop)
        for _ in threads:
            assert opened.acquire(timeout=10), "a stream did not open"
        for n in range(rounds):
            checking[0] = n % 2 == 0
            envelope = {"id": f"stream-{n}", "from": SENDER, "act": "say", "text": f"streamed {n}",
                        "to": [{"kind": "agent", "id": RECIPIENT}]}
            began[n] = time.perf_counter()
            assert post(url, "/v1/send", envelope, sender)[0] == 200
            assert done[n].wait(10), f"stream-{n} did not reach all {STREAMS} streams"
    finally:
        stop.set()
        events.stream = original
    fanout = {"with": [], "without": []}
    for n in range(rounds):
        fanout["with" if n % 2 == 0 else "without"] += [(t - began[n]) * 1000 for t in arrivals[n]]
    return cpu_per_event, fanout


def run(rounds, ports):
    board_port = free_ports(ports)[0]
    with any_board(board_port) as board:
        report = measure(rounds, [p for p in ports if p != board_port], Board(board.url, board.token))
    report["board"] = board.url
    return report


def measure(rounds, ports, board):
    folder = tempfile.TemporaryDirectory()
    db = open_db(os.path.join(folder.name, "hub.sqlite3"))
    db.board = board
    (sender, recipient), owners = seed(db)
    server = create_server(db, "127.0.0.1", free_ports(ports)[0])
    url = "http://127.0.0.1:%d" % server.server_address[1]
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    checked, admit = delivery._refusal, network.admit
    timings = {"with": {"send": [], "inbox": []}, "without": {"send": [], "inbox": []}}
    try:
        for n in range(rounds * 2 + 20):
            mode = "with" if n % 2 == 0 else "without"
            delivery._refusal = checked if mode == "with" else (lambda *args: None)
            network.admit = admit if mode == "with" else (lambda ctx, scope, body: ctx.caller.space or network.SPACE)
            envelope = {"id": f"perf-{n}", "from": SENDER, "act": "say", "text": f"message {n}",
                        "to": [{"kind": "agent", "id": RECIPIENT}]}
            began = time.perf_counter()
            status, _ = post(url, "/v1/send", envelope, sender)
            sent = time.perf_counter()
            status_inbox, body = post(url, "/v1/inbox", {}, recipient)
            done = time.perf_counter()
            assert status == 200 and status_inbox == 200 and [m["id"] for m in body["messages"]] == [envelope["id"]]
            assert post(url, "/v1/receipts", {"message": envelope["id"], "state": "read"}, recipient)[0] == 200
            if n >= 20:
                timings[mode]["send"].append((sent - began) * 1000)
                timings[mode]["inbox"].append((done - sent) * 1000)
        delivery._refusal, network.admit = checked, admit
        cpu, fanout = streamed_checks(db, url, sender, owners, min(rounds, 200))
    finally:
        delivery._refusal, network.admit = checked, admit
        server.shutdown()
        server.server_close()
    direct = check_only(db, 2000)
    streamed = stream_check(db, 2000)
    folder.cleanup()
    report = {"rounds_per_mode": rounds, "members": MEMBERS, "repos_per_member": REPOS + 1,
              "check_alone_ms": {"p50": round(pct(direct, 50), 4), "p95": round(pct(direct, 95), 4)},
              "stream_check_ms": {"p50": round(pct(streamed, 50), 4), "p95": round(pct(streamed, 95), 4)},
              "open_streams": STREAMS,
              "stream_check_cpu_ms_per_event": {"p50": round(pct(cpu, 50), 4), "p95": round(pct(cpu, 95), 4)},
              "stream_fanout_ms": {mode: {"p50": round(pct(samples, 50), 3), "p95": round(pct(samples, 95), 3)}
                                   for mode, samples in fanout.items()}}
    report["stream_added_p95_ms"] = round(report["stream_fanout_ms"]["with"]["p95"]
                                          - report["stream_fanout_ms"]["without"]["p95"], 3)
    report["stream_added_gated"] = ("no: it is the sum of one check per open stream, run one after another on the "
                                    "hub's one Python interpreter, so it grows with the number of streams; the gate "
                                    "counts each stream's check, stream_check_cpu_ms_per_event")
    for mode, parts in timings.items():
        report[mode] = {name: {"p50": round(pct(samples, 50), 3), "p95": round(pct(samples, 95), 3)}
                        for name, samples in parts.items()}
    report["added_p95_ms"] = {name: round(report["with"][name]["p95"] - report["without"][name]["p95"], 3)
                              for name in ("send", "inbox")}
    worst = max(report["check_alone_ms"]["p95"], report["stream_check_ms"]["p95"],
                report["stream_check_cpu_ms_per_event"]["p95"], *report["added_p95_ms"].values())
    report["result"] = "PASS" if worst < BUDGET_MS else "FAIL"
    return report


def main():
    parser = argparse.ArgumentParser(description="Delivery with and without the access gate and the delivery check "
                                                 "on the same hub, and the stream check with 20 open streams; each "
                                                 "check must add under 5 ms p95. The 20-stream fan-out is reported, "
                                                 "not gated: it adds up one check per stream.")
    parser.add_argument("--rounds", type=int, default=500)
    parser.add_argument("--ports", default="8810-8814", help="the range to take the Board's and the hub's ports from")
    args = parser.parse_args()
    report = run(args.rounds, list(port_range(args.ports)))
    print(json.dumps(report, indent=1))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
