import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PASTOR_LOG", "off")

from hub import decisions, registry
from hub.db import transaction
from tests.board_serve import any_board, free_ports, port_range
from tests.support import LiveHub
from tests.test_decisions import JAN, JESUS, SPACE, Table, plan

DECISIONS = 250
BUDGET_MS = 20.0
RESULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "budget_results.json")


def agreement(table, thread):
    return [(JESUS, table.envelope(JESUS, "share_context", thread)), (JAN, table.envelope(JAN, "share_context", thread)),
            (JESUS, table.envelope(JESUS, "propose", thread, data=[plan((JESUS, "add reason"), (JAN, "switch callers"))])),
            (JAN, table.envelope(JAN, "accept", thread))]


def summary(name, samples):
    cuts = statistics.quantiles(samples, n=100)
    print(f"{name:<12} n={len(samples)} p50={cuts[49]:.2f} ms p95={cuts[94]:.2f} ms p99={cuts[98]:.2f} ms "
          f"max={max(samples):.2f} ms")
    return cuts[94]


def measure(hub):
    try:
        table = Table(hub)
        over_http, in_process = [], []
        for _ in range(DECISIONS):
            thread, _ = table.open()
            for agent, envelope in agreement(table, thread):
                began = time.perf_counter()
                status, body = hub.post("/v1/decide", envelope, table.tokens[agent])
                over_http.append((time.perf_counter() - began) * 1000)
                assert status == 200, body
        callers = {agent: registry.Caller(agent, agent.split("/")[0], "agent", SPACE) for agent in (JESUS, JAN)}
        for _ in range(DECISIONS):
            thread, _ = table.open()
            for agent, envelope in agreement(table, thread):
                began = time.perf_counter()
                with transaction(hub.db) as tx:
                    decisions.act(tx, callers[agent], envelope)
                in_process.append((time.perf_counter() - began) * 1000)
    finally:
        hub.close()
    return over_http, in_process


def main():
    parser = argparse.ArgumentParser(description=f"{DECISIONS} two-agent agreements over HTTP and in process; "
                                                 f"the p95 over HTTP must stay under {BUDGET_MS:.0f} ms.")
    parser.add_argument("--ports", default="8810-8814", help="the range to take the Board's and the hub's ports from")
    ports = port_range(parser.parse_args().ports)
    board_port = free_ports(ports)[0]
    with any_board(board_port) as board:
        print(f"board at {board.url}", flush=True)
        over_http, in_process = measure(LiveHub(board=board, port=free_ports(p for p in ports if p != board_port)[0]))
    p95 = summary("over HTTP", over_http)
    summary("in process", in_process)
    try:
        with open(RESULTS, encoding="utf-8") as f:
            results = json.load(f)
    except (OSError, ValueError):
        results = {}
    results["negotiate.p95_ms"] = round(p95, 2)
    with open(RESULTS, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1, sort_keys=True)
    print(f"negotiate.p95_ms = {p95:.2f} (budget {BUDGET_MS:.0f}) written to {RESULTS}")
    return 0 if p95 <= BUDGET_MS else 1


if __name__ == "__main__":
    sys.exit(main())
