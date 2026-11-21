import argparse
import heapq
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.request
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PASTOR_LOG", "off")

from hub.registry import OFFLINE_AFTER_MS
from tests.board_serve import any_board, free_ports, port_range
from tests.support import LiveHub

AGENTS, SPACES, BEAT_S, BUDGET_MS = 50, 5, 20.0, 50.0
SILENT, WAITING_PER_SILENT = 10, 5


def post(url, path, body, token):
    request = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read())


def pct(samples, q):
    ordered = sorted(samples)
    return ordered[max(0, -(-len(ordered) * q // 100) - 1)]


def beat(url, seconds, silent_after_s):
    tokens = json.load(sys.stdin)
    began = time.monotonic()
    due = [(began + i * BEAT_S / len(tokens), i) for i in range(len(tokens))]
    heapq.heapify(due)
    rtts, errors = [], 0
    while due:
        at, i = heapq.heappop(due)
        if at - began > seconds:
            break
        time.sleep(max(0.0, at - time.monotonic()))
        if i < SILENT and at - began > silent_after_s:
            continue
        sent = time.perf_counter()
        status, _ = post(url, "/v1/agents/signal", {"signal": "heartbeat"}, tokens[i])
        rtts.append((time.perf_counter() - sent) * 1000)
        errors += status != 200
        heapq.heappush(due, (at + BEAT_S, i))
    json.dump({"rtts": rtts, "errors": errors}, sys.stdout)


def run(seconds, silent_after_s, ports):
    board_port = free_ports(ports)[0]
    with any_board(board_port) as board:
        return measure(seconds, silent_after_s, board, free_ports(p for p in ports if p != board_port)[0])


def measure(seconds, silent_after_s, board, port):
    print(f"board at {board.url}", flush=True)
    agents = [(f"o{i % 7}", f"o{i % 7}/claude-code#{i}", f"github.com/perf/repo{i % SPACES}") for i in range(AGENTS)]
    hub = LiveHub(owners=tuple(sorted({owner for owner, _, _ in agents})), board=board, port=port)
    try:
        tokens = [hub.register(owner, agent, space=space) for owner, agent, space in agents]
        for token in tokens:
            assert post(hub.url, "/v1/agents/signal", {"signal": "session_start"}, token)[0] == 200
        for i in range(SILENT):
            sender = SILENT + (i % SPACES)
            assert agents[sender][2] == agents[i][2]
            for n in range(WAITING_PER_SILENT):
                envelope = {"id": f"perf-{i}-{n}", "from": agents[sender][1], "act": "ask", "text": f"question {n}",
                            "to": [{"kind": "agent", "id": agents[i][1]}]}
                assert post(hub.url, "/v1/send", envelope, tokens[sender])[0] == 200
        clients = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "--beat", hub.url,
                                    "--seconds", str(seconds), "--silent-after", str(silent_after_s)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        clients.stdin.write(json.dumps(tokens))
        clients.stdin.close()
        ticks, parts = [], {name: [] for name, _ in hub.server.ticks}
        next_tick = time.monotonic() + 1
        while clients.poll() is None:
            time.sleep(max(0.0, next_tick - time.monotonic()))
            next_tick += 1
            began = time.perf_counter()
            for name, front_door in hub.server.ticks:
                started = time.perf_counter()
                try:
                    front_door(hub.db)
                except NotImplementedError:
                    pass
                parts[name].append((time.perf_counter() - started) * 1000)
            ticks.append((time.perf_counter() - began) * 1000)
        beats = json.loads(clients.stdout.read())
        clients.stdout.close()
        status, rows = hub.get(f"/v1/presence?space={agents[0][2]}", hub.frontend_tokens[agents[0][0]])
        offline = sum(row["state"] == "offline" for row in rows)
    finally:
        hub.close()
    return ticks, parts, beats, offline


def main():
    parser = argparse.ArgumentParser(description=f"{AGENTS} agents heartbeat every {BEAT_S:.0f} s against an in-process "
                                                 f"hub; {SILENT} of them fall silent and time out mid-run. Reports the "
                                                 f"hub tick p95, budget {BUDGET_MS:.0f} ms.")
    parser.add_argument("--seconds", type=float, default=120.0)
    parser.add_argument("--silent-after", type=float, default=30.0)
    parser.add_argument("--ports", default="8810-8814", help="the range to take the Board's and the hub's ports from")
    parser.add_argument("--beat", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.beat:
        beat(args.beat, args.seconds, args.silent_after)
        return 0
    if args.silent_after + BEAT_S + OFFLINE_AFTER_MS / 1000 >= args.seconds:
        parser.error("--seconds must leave room for the silent agents to time out")
    ticks, parts, beats, offline = run(args.seconds, args.silent_after, port_range(args.ports))
    p95 = pct(ticks, 95)
    print(f"hub tick: n={len(ticks)} p50={statistics.median(ticks):.2f} ms p95={p95:.2f} ms max={max(ticks):.2f} ms")
    for name, samples in sorted(parts.items(), key=lambda item: -pct(item[1], 95)):
        print(f"  {name:<26} p95={pct(samples, 95):.2f} ms max={max(samples):.2f} ms")
    print(f"heartbeat round trip: n={len(beats['rtts'])} p50={statistics.median(beats['rtts']):.2f} ms "
          f"p95={pct(beats['rtts'], 95):.2f} ms errors={beats['errors']}")
    print(f"silent agents offline at the end, first space: {offline} of {SILENT // SPACES}")
    ok = p95 < BUDGET_MS and beats["errors"] == 0 and offline == SILENT // SPACES
    print(f"{'PASS' if ok else 'FAIL'} hub tick p95 {p95:.2f} ms, budget {BUDGET_MS:.0f} ms")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
