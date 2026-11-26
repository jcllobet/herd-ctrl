import argparse
import json
import os
import shutil
import sys
import threading
import time
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from tests.board_serve import port_range
from tests.live_handoff import Stack, status_line
from tests.live_presence import wait_until

FAKE = """#!{python}
import json, os, shlex, sys, time, urllib.request
argv = sys.argv[1:]
if "--resume" in argv:
    sys.exit(0)
session = argv[argv.index("--session-id") + 1]
settings = json.load(open(argv[argv.index("--settings") + 1]))
command = next(h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"] if "pre.sh" in h["command"])
_, url, harness, key = shlex.split(command)[:4]
sys.stdin.read()
path = os.path.join(os.getcwd(), "taker.py")
body = {{"session_id": session, "cwd": os.getcwd(), "hook_event_name": "PreToolUse", "tool_name": "Write",
        "tool_input": {{"file_path": path, "content": "taken = 1\\n"}}}}
request = urllib.request.Request(url + "/hook/pre-tool?harness=" + harness, data=json.dumps(body).encode(),
                                 headers={{"Content-Type": "application/json",
                                          open(key).read().split(":", 1)[0].strip(): open(key).read().split(":", 1)[1].strip()}})
urllib.request.urlopen(request, timeout=10).read()
open(path, "w").write("taken = 1\\n")
"""


def p95(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))], 1)


class Synthetic:
    def __init__(self, stack: Stack, n: int):
        self.label, self.session_id = f"perf-{n}", f"perf-session-{n}-{int(time.time())}"
        self.stack = stack

    def hook(self, route: str, event: str, **extra) -> Optional[tuple]:
        body = {"session_id": self.session_id, "cwd": self.stack.jesus.clone, "transcript_path": "",
                "hook_event_name": event, **extra}
        try:
            return self.stack.jesus.hook(route, body)
        except ValueError:
            return None

    def hold(self) -> str:
        self.hook("/hook/session", "SessionStart")
        task = self.stack.new_task(f"Create {self.label.replace('-', '_')}_done.py with one line: done = True.")
        self.stack.jesus.local("pastor_task", self.session_id, action="claim", task=task)
        path = os.path.join(self.stack.jesus.clone, f"{self.label}.py")
        with open(path, "w") as out:
            out.write(f"{self.label.replace('-', '_')} = 1\n")
        self.hook("/hook/post-tool", "PostToolUse", tool_name="Write", tool_input={"file_path": path, "content": ""})
        return task


def offered_ms(stack: Stack, task: str, timeout: float) -> Optional[int]:
    found = wait_until(lambda: stack.of_type("handoff.offered", task), timeout, 0.2)
    return found[0]["at_ms"] if found else None


def first_edit_ms(stack: Stack, task: str, timeout: float) -> Optional[int]:
    found = wait_until(lambda: [e for e in stack.of_type("intent.granted", task)
                                if e["actor"].startswith("jan/")], timeout, 0.5)
    return found[0]["at_ms"] if found else None


def simulated(stack: Stack, samples: int) -> tuple:
    to_offer, to_edit = [], []
    for n in range(samples):
        agent = Synthetic(stack, n)
        task = agent.hold()
        began = int(time.time() * 1000)
        status_line(stack, agent, 99)
        threading.Thread(target=agent.hook, args=("/hook/wait", "Stop"), daemon=True).start()
        offered = offered_ms(stack, task, 90)
        edited = first_edit_ms(stack, task, 60) if offered else None
        if offered:
            to_offer.append((offered - began) / 1000)
        if offered and edited:
            to_edit.append((edited - offered) / 1000)
        wait_until(lambda: (stack.task(task).get("paused") or {}).get("by", "").startswith("jan/"), 60)
    return to_offer, to_edit


def offer_to_first_edit(stack: Stack, tasks: List[str], timeout: float) -> List[float]:
    took = []
    for task in tasks:
        offer = offered_ms(stack, task, 90)
        edit = first_edit_ms(stack, task, timeout)
        if offer and edit:
            took.append((edit - offer) / 1000)
    return took


def run(stack: Stack, args) -> dict:
    stack.install(stack.jesus)
    stack.install(stack.jan, "--allow-takeovers")
    fake = os.path.join(stack.folder, "fake-claude")
    with open(fake, "w") as out:
        out.write(FAKE.format(python=sys.executable))
    os.chmod(fake, 0o755)
    stack.jesus.start(PASTOR_SAME_AGENT_S="10", PASTOR_USAGE_LINE="0.99")
    stack.jan.start(PASTOR_CLAUDE_BIN=fake, PASTOR_USAGE_LINE="0.99")
    answers = [stack.put("/v1/network/settings", {"token_sharing": "on"}, "jesus"),
               stack.put("/v1/network/me/handoffs", {"give": "auto"}, "jesus"),
               stack.put("/v1/network/me/handoffs", {"take": "on", "sessions": "on", "daily": 100, "at_once": 20,
                                                     "reserve": 1.0}, "jan")]
    if any(status != 200 for status, _ in answers):
        raise SystemExit(f"FAIL setup: the sharing settings were refused: {answers}")
    results = {}
    to_offer, to_edit = simulated(stack, args.samples)
    results["usage signal to offer (simulated agents, status line then Stop)"] = to_offer
    results["offer to the successor's first edit (simulated takeover sessions)"] = to_edit
    stack.jan.stop()
    stack.jan.start(PASTOR_USAGE_LINE="0.99", PASTOR_TAKEOVER_MODEL="haiku",
                    PASTOR_TAKEOVER_SETTING_SOURCES="project,local")
    real = []
    for n in range(args.real):
        agent = Synthetic(stack, 100 + n)
        task = agent.hold()
        status_line(stack, agent, 99)
        threading.Thread(target=agent.hook, args=("/hook/wait", "Stop"), daemon=True).start()
        real.append(task)
        offer_to_first_edit(stack, [task], 300)
        wait_until(lambda: stack.task(task)["state"] in ("completed", "paused", "ready"), 300, 2)
    results["offer to the successor's first edit (real Claude Code takeovers)"] = offer_to_first_edit(stack, real, 5)
    lapse = Synthetic(stack, 200)
    task = lapse.hold()
    began = int(time.time() * 1000)
    stack.jesus.kill()
    at = offered_ms(stack, task, args.lease_s + 240)
    results[f"silent stop (daemon killed, lease {args.lease_s} s) to offer"] = [(at - began) / 1000] if at else []
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Handoff timings: usage signal to offer, a silent stop to offer, "
                                                 "and offer to the successor's first edit.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "perf-handoff-" + time.strftime("%H%M%S")))
    parser.add_argument("--ports", default="8810-8814")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--real", type=int, default=3)
    parser.add_argument("--lease-s", type=int, default=300, help="the task lease; 300 is the real one")
    args = parser.parse_args()
    env = {"PASTOR_TASK_LEASE_S": str(args.lease_s), "PASTOR_HANDOFF_OFFER_S": "300", "PASTOR_SAME_AGENT_S": "10",
           "PASTOR_WAKE_REDELIVER_S": "15"}
    stack = Stack(args.folder, port_range(args.ports), env)
    budgets = {"usage signal": 60, "silent stop": 360, "offer to": 180}
    failed = 0
    try:
        results = run(stack, args)
    finally:
        stack.close()
        shutil.rmtree(args.folder, ignore_errors=True)
    for name, values in results.items():
        budget = next(b for key, b in budgets.items() if name.startswith(key))
        worst = p95(values)
        ok = worst is not None and worst < budget
        failed += not ok
        median = round(sorted(values)[len(values) // 2], 1) if values else None
        print(f"{'PASS' if ok else 'FAIL'} {name}: n={len(values)} p95={worst} s median={median} s "
              f"(budget {budget} s) {json.dumps([round(v, 1) for v in values])}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
