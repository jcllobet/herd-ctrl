import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from typing import List

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon import KEY_HEADER, snapshot
from local.daemon.model import agent_id
from tests.board_serve import port_range
from tests.live_presence import DAEMON_KEYS, Steps, call, wait_until
from tests.live_wake import BRIEF, Stack, install_twice, sender

REAL, SIMULATED = 5, 15
ANSWER_BUDGET_S, CPU_BUDGET, SNAPSHOT_BUDGET_S = 60.0, 1.0, 2.0


def p(values: List[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def ask(stack: Stack, jan: str, to: str, token: str) -> str:
    status, sent = stack.jan.local("pastor_send", jan, to=to, act="ask",
                                   text=f"{token}: answer with pastor_send(in_reply_to=...) quoting {token}, "
                                        "nothing else.")
    if status != 200:
        raise SystemExit(f"FAIL setup: jan could not send to {to} ({status}): {sent}")
    return sent["message"]["id"]


def real_wakes(stack: Stack, jan: str, idle_s: float, count: int) -> List[float]:
    session = stack.session("perf")
    if not session.say(BRIEF):
        return []
    agent = agent_id("jesus", "claude-code", session.session_id)
    took = []
    for i in range(count):
        time.sleep(idle_s)
        began = time.monotonic()
        message = ask(stack, jan, agent, f"L3-PERF-{i}")
        if wait_until(lambda: stack.answer_to(message, agent), ANSWER_BUDGET_S * 2, 0.2):
            took.append(time.monotonic() - began)
        wait_until(lambda: len(session.results) >= i + 2, 60, 0.5)
    session.close()
    return took


def simulated_wakes(stack: Stack, jan: str, count: int) -> List[float]:
    sid = f"perf-sim-{os.getpid()}"
    agent = agent_id("jesus", "claude-code", sid)
    body = {"session_id": sid, "cwd": stack.jesus.clone, "transcript_path": os.path.join(stack.folder, "sim.jsonl")}
    stack.jesus.hook("/hook/session", {**body, "hook_event_name": "SessionStart"})
    wait_until(lambda: stack.presence(agent), 15, 0.1)
    took = []
    for i in range(count):
        woke = {}
        waiter = threading.Thread(target=lambda: woke.update(text=raw_post(
            f"{stack.jesus.url}/hook/wait?harness=claude-code", {**body, "hook_event_name": "Stop"},
            DAEMON_KEYS[stack.jesus.url])), daemon=True)
        waiter.start()
        wait_until(lambda: any(s["waiting"] and s["agent"] == agent for s in call(f"{stack.jesus.url}/status")[1]
                               ["sessions"]), 10, 0.05)
        began = time.monotonic()
        message = ask(stack, jan, agent, f"L3-SIM-{i}")
        waiter.join(60)
        stack.jesus.local("pastor_send", sid, to="jan", in_reply_to=message, text=f"L3-SIM-{i}")
        if f"L3-SIM-{i}" in woke.get("text", "") and wait_until(lambda: stack.answer_to(message, agent), 30, 0.05):
            took.append(time.monotonic() - began)
    stack.jesus.hook("/hook/session", {**body, "hook_event_name": "SessionEnd"})
    return took


def raw_post(url: str, body: dict, key: str) -> str:
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", KEY_HEADER: key})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode()


def cpu_seconds(pid: int) -> float:
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    minutes, _, seconds = text.rpartition(":")
    return int(minutes or 0) * 60 + float(seconds)


def idle_cpu(stack: Stack, seconds: float) -> float:
    pid = stack.jesus.process.pid
    before, began = cpu_seconds(pid), time.monotonic()
    time.sleep(seconds)
    return 100 * (cpu_seconds(pid) - before) / (time.monotonic() - began)


def snapshots(stack: Stack, runs: int = 20) -> List[float]:
    took = []
    snaps = snapshot.Snapshots(os.path.join(stack.folder, "perf-home"))
    since, baseline = snaps.baseline(stack.jesus.clone)
    for i in range(runs):
        for name in ("snap_a.py", "snap_b.py"):
            with open(os.path.join(stack.jesus.clone, name), "w") as out:
                out.write(f"value = {i}\n")
        began = time.monotonic()
        saved = snaps.save(stack.jesus.clone, "t_perf", baseline, since)
        snaps.push(stack.jesus.clone, "t_perf", saved.commit)
        took.append(time.monotonic() - began)
    return took


def untracked(stack: Stack, steps: Steps, count: int = 20000) -> None:
    for when in ("after", "before"):
        clone = os.path.join(stack.folder, f"many-{when}")
        subprocess.run(["git", "clone", "-q", stack.origin, clone], check=True)
        snaps = snapshot.Snapshots(os.path.join(stack.folder, f"many-{when}-home"))
        made = os.path.join(clone, "generated")

        def generate():
            os.makedirs(made)
            for i in range(count):
                with open(os.path.join(made, f"g{i:05d}.txt"), "w") as out:
                    out.write(f"generated {i}\n")
        if when == "before":
            generate()
        began = time.monotonic()
        since, baseline = snaps.baseline(clone)
        claim_s = time.monotonic() - began
        if when == "after":
            generate()
        times = []
        for _ in range(3):
            began = time.monotonic()
            saved = snaps.save(clone, "t_many", baseline, since)
            times.append(time.monotonic() - began)
        landed = snaps.push(clone, "t_many", saved.commit) if saved.commit else None
        pushed = len(subprocess.run(["git", "ls-tree", "-r", "--name-only", saved.commit, "generated"], cwd=stack.origin,
                                    capture_output=True, text=True).stdout.split()) if landed else 0
        many = sum(w["why"] == "too_many" for w in saved.withheld)
        steps.check(f"{count} untracked files made {when} the claim", pushed <= snapshot.MAX_PATHS,
                    f"claim {claim_s:.2f} s, first save {times[0]:.2f} s, rescans {times[1]:.2f} s and {times[2]:.2f} s; "
                    f"{pushed} files pushed, {many} withheld too_many (the record lists {min(len(saved.withheld), 200)})")
        shutil.rmtree(clone, ignore_errors=True)


def report(steps: Steps, name: str, values: List[float], budget: float, expected: int, unit: str = "s") -> None:
    if not values:
        steps.check(name, False, "no measurements")
        return
    steps.check(name, len(values) == expected and p(values, 0.95) <= budget,
                f"n={len(values)} of {expected}, p50 {p(values, 0.5):.2f} {unit}, p95 {p(values, 0.95):.2f} {unit}, "
                f"max {max(values):.2f} {unit}, budget p95 {budget} {unit}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake to answer over 20 wakes, daemon idle CPU, snapshot time.")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "perf-wake-" + time.strftime("%H%M%S")))
    parser.add_argument("--ports", default="8810-8819")
    parser.add_argument("--idle-s", type=float, default=5)
    parser.add_argument("--cpu-s", type=float, default=60)
    parser.add_argument("--real", type=int, default=REAL, help="how many wakes go to real Claude Code")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    steps = Steps()
    stack = Stack(args.folder, port_range(args.ports))
    try:
        for laptop in (stack.jesus, stack.jan):
            laptop.start()
        install_twice(stack, steps)
        jan = sender(stack)
        real = real_wakes(stack, jan, args.idle_s, args.real) if args.real else []
        simulated = simulated_wakes(stack, jan, REAL + SIMULATED - args.real)
        if args.real:
            report(steps, "wake to answer, real Claude Code (haiku) through the Stop hook", real, ANSWER_BUDGET_S,
                   args.real)
        report(steps, "wake to answer, simulated session (a script answers at once)", simulated, ANSWER_BUDGET_S,
               REAL + SIMULATED - args.real)
        report(steps, "wake to answer, all 20 wakes", real + simulated, ANSWER_BUDGET_S, REAL + SIMULATED)
        cpu = idle_cpu(stack, args.cpu_s)
        steps.check(f"daemon idle CPU over {args.cpu_s:.0f} s", cpu < CPU_BUDGET, f"{cpu:.3f} % of one core")
        report(steps, "snapshot of two edited files, save and push to a local bare origin", snapshots(stack),
               SNAPSHOT_BUDGET_S, 20)
        untracked(stack, steps)
    finally:
        stack.close()
    print(f"{'PASS' if steps.failed == 0 else 'FAIL'} overall: {steps.failed} failed; logs in {args.folder}", flush=True)
    if steps.failed == 0 and not args.keep:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 1 if steps.failed else 0


if __name__ == "__main__":
    sys.exit(main())
