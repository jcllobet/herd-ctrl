import argparse
import math
import os
import secrets
import shutil
import statistics
import sys
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon.model import agent_id
from tests.board_serve import port_range
from tests.live_ask import BRIEF, QUESTION, SPACE, AskStack, ask, asker, install, transcript_of
from tests.live_presence import wait_until

BUDGET_S = 60
FAKE = """import json, sys
sys.stdin.read()
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "simulated answer"}))
"""


def p95(values):
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def timed(stack: AskStack, jan: str, agent: str) -> float:
    began = time.monotonic()
    shown = ask(stack, jan, agent, QUESTION, repo=SPACE)
    ended = wait_until(lambda: stack.ended(shown["ask"]), BUDGET_S * 3, 0.2)
    if not ended or ended["state"] != "answered":
        raise SystemExit(f"FAIL question {shown['ask']} ended {(ended or {}).get('state')}: {(ended or {}).get('reason')}")
    return time.monotonic() - began


def report(label: str, values) -> None:
    print(f"{label}: n={len(values)} median={statistics.median(values):.1f} s p95={p95(values):.1f} s "
          f"max={max(values):.1f} s", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask to answer time: real Claude Code forks and simulated forks.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "perf-ask-" + time.strftime("%H%M%S")))
    parser.add_argument("--ports", default="8815-8819")
    parser.add_argument("--real", type=int, default=5, help="questions answered by a real Claude Code fork")
    parser.add_argument("--total", type=int, default=20)
    args = parser.parse_args()
    stack = AskStack(args.folder, port_range(args.ports))
    real, simulated = [], []
    try:
        install(stack)
        for laptop in (stack.jesus, stack.jan):
            laptop.start()
        jan = asker(stack)
        working = stack.session("working")
        if not working.say(BRIEF.format(nick=f"blue{secrets.token_hex(2)}")):
            raise SystemExit("FAIL setup: the real Claude Code session did not answer its first prompt")
        agent = agent_id("jesus", "claude-code", working.session_id)
        real = [timed(stack, jan, agent) for _ in range(args.real)]
        fake = os.path.join(args.folder, "fake-claude")
        with open(fake, "w") as out:
            out.write(f"#!{sys.executable}\n{FAKE}")
        os.chmod(fake, 0o755)
        stack.jesus.stop()
        os.environ["PASTOR_CLAUDE_BIN"] = fake
        stack.jesus.start()
        simulated = [timed(stack, jan, agent) for _ in range(args.total - args.real)]
    finally:
        os.environ.pop("PASTOR_CLAUDE_BIN", None)
        stack.close()
        for session in stack.sessions:
            shutil.rmtree(os.path.dirname(transcript_of(session.session_id) or "/nonexistent/x"), ignore_errors=True)
    report("real Claude Code fork (haiku)", real)
    report("simulated fork (no model call)", simulated)
    everything = real + simulated
    report("all", everything)
    ok = p95(everything) < BUDGET_S
    print(f"{'PASS' if ok else 'FAIL'} ask to answer p95 {p95(everything):.1f} s against {BUDGET_S} s", flush=True)
    shutil.rmtree(args.folder, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
