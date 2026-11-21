import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PASTOR_LOG", "off")

from contract.platform import now_ms
from hub import delivery, network, registry
from hub.api import create_server
from hub.db import open_db, transaction
from hub.registry import register_agent

MEMBERS, REPOS, BUDGET_MS = 50, 200, 5.0
REPO = "github.com/perf/repo0"
SENDER, RECIPIENT = "m0/claude-code#perf", "m1/claude-code#perf"


def pct(samples, q):
    ordered = sorted(samples)
    return ordered[max(0, -(-len(ordered) * q // 100) - 1)]


def free_port():
    for port in range(8810, 8815):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("FAIL setup: no free port in 8810-8814")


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
    with transaction(db) as tx:
        for i in range(MEMBERS):
            login = f"m{i}"
            register_agent(tx, {"agent": login, "owner": login, "kind": "human"}, "owner")
            network.found(tx, login)
            repos = [f"github.com/perf/repo{(i + r) % (REPOS * 2)}" for r in range(REPOS)]
            network.set_repos(tx, login, repos + [REPO], "perf")
        return [register_agent(tx, {"agent": agent, "owner": agent.split("/")[0], "space": REPO,
                                    "kind": "local_harness"}, "agent") for agent in (SENDER, RECIPIENT)]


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
    for _ in range(rounds):
        began = time.perf_counter()
        assert delivery.may_stream(db, caller, event)
        samples.append((time.perf_counter() - began) * 1000)
    return samples


def run(rounds):
    folder = tempfile.TemporaryDirectory()
    db = open_db(os.path.join(folder.name, "hub.sqlite3"))
    sender, recipient = seed(db)
    server = create_server(db, "127.0.0.1", free_port())
    url = "http://127.0.0.1:%d" % server.server_address[1]
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    checked = delivery._refusal
    timings = {"with": {"send": [], "inbox": []}, "without": {"send": [], "inbox": []}}
    try:
        for n in range(rounds * 2 + 20):
            mode = "with" if n % 2 == 0 else "without"
            delivery._refusal = checked if mode == "with" else (lambda *args: None)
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
    finally:
        delivery._refusal = checked
        server.shutdown()
        server.server_close()
    direct = check_only(db, 2000)
    streamed = stream_check(db, 2000)
    folder.cleanup()
    report = {"rounds_per_mode": rounds, "members": MEMBERS, "repos_per_member": REPOS + 1,
              "check_alone_ms": {"p50": round(pct(direct, 50), 4), "p95": round(pct(direct, 95), 4)},
              "stream_check_ms": {"p50": round(pct(streamed, 50), 4), "p95": round(pct(streamed, 95), 4)}}
    for mode, parts in timings.items():
        report[mode] = {name: {"p50": round(pct(samples, 50), 3), "p95": round(pct(samples, 95), 3)}
                        for name, samples in parts.items()}
    report["added_p95_ms"] = {name: round(report["with"][name]["p95"] - report["without"][name]["p95"], 3)
                              for name in ("send", "inbox")}
    worst = max(report["check_alone_ms"]["p95"], report["stream_check_ms"]["p95"], *report["added_p95_ms"].values())
    report["result"] = "PASS" if worst < BUDGET_MS else "FAIL"
    return report


def main():
    parser = argparse.ArgumentParser(description="Delivery with and without the membership and access check on "
                                                 "the same hub; the check must add under 5 ms p95.")
    parser.add_argument("--rounds", type=int, default=500)
    args = parser.parse_args()
    report = run(args.rounds)
    print(json.dumps(report, indent=1))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
