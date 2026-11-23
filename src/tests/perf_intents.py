import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local import guard
from local.daemon.client import key_file
from tests.board_serve import ServedHub, free_ports, port_range
from tests.live_presence import call, daemon_started, git

PRE = os.path.join(SRC, "local", "hooks", "pre.sh")
SPACE = "local/origin"
CALLS = 200
SIDE_CALLS = 50
HELD = 500
OTHERS = 10
BUDGET_MS = 300
FUNCTIONS = 4
CALC = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(FUNCTIONS)) + \
    "".join(f"def g{i}(x):\n    return x * {i}\n\n\n" for i in range(20))


def summary(samples):
    ordered = sorted(samples)
    p95 = ordered[max(0, int(round(0.95 * len(ordered))) - 1)]
    return {"n": len(ordered), "median_ms": round(statistics.median(ordered), 1), "p95_ms": round(p95, 1),
            "max_ms": round(ordered[-1], 1)}


def hook(url: str, home: str, body: dict) -> tuple:
    began = time.perf_counter()
    done = subprocess.run(["sh", PRE, url, "claude-code", key_file(home)], input=json.dumps(body).encode(),
                          capture_output=True, timeout=10)
    took = (time.perf_counter() - began) * 1000
    reply = json.loads(done.stdout or b"{}")
    return took, (reply.get("hookSpecificOutput") or {}).get("permissionDecision", "allow")


def seed(served: ServedHub) -> int:
    owner = served.tokens["jan"]["owner"]
    made = 0
    for n in range(OTHERS):
        agent = f"jan/perf#{n:02d}"
        status, card = call(f"{served.url}/v1/agents/register", {"agent": agent, "owner": "jan", "space": SPACE,
                                                                  "kind": "local_harness"}, owner)
        token = card["token"]
        call(f"{served.url}/v1/agents/signal", {"signal": "session_start"}, token)
        status, task = call(f"{served.url}/v1/tasks", {"text": f"perf task {n}"}, token)
        status, held = call(f"{served.url}/v1/tasks/{task['id']}/claim", {}, token)
        per = HELD // OTHERS
        if n == 0:
            edits = [{"file": "calc.py", "regions": [f"g{i}" for i in range(20)]}]
            edits += [{"file": f"pkg/m{n}_{k}.py", "regions": [f"h{j}" for j in range(10)]} for k in range(3)]
        else:
            edits = [{"file": f"pkg/m{n}_{k}.py", "regions": [f"h{j}" for j in range(10)]} for k in range(per // 10)]
        status, answer = call(f"{served.url}/v1/intents/request", {"task": task["id"], "claim": held["claim"],
                                                                    "edits": edits}, token)
        if status != 200 or not answer.get("granted"):
            raise SystemExit(f"FAIL setup: seeding intents answered {status}: {answer}")
        made += sum(len(e["regions"]) for e in edits)
    return made


def hub_ms(folder: str, path: str) -> list:
    found = []
    with open(os.path.join(folder, "hub.log"), errors="replace") as file:
        for line in file:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("event") == "http.request" and entry.get("path") == path:
                found.append(float(entry["ms"]))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-edit and pre-push hook cost with 500 held intents in the "
                                                 "repository.")
    parser.add_argument("--ports", default="8810-8814")
    parser.add_argument("--folder", default=os.path.join("/tmp/pastor-v2-live", "perf-intents-" + time.strftime("%H%M%S")))
    args = parser.parse_args()
    os.makedirs(args.folder)
    ports = port_range(args.ports)
    served = ServedHub(args.folder, ports, env={"PASTOR_LOG": "on"}).start()
    home, clone, origin = (os.path.join(args.folder, name) for name in ("home", "clone", "origin.git"))
    daemon = None
    try:
        taken = {int(served.url.rsplit(":", 1)[1]), int(served.board.url.split(":")[2].split("/")[0])}
        port = free_ports([p for p in ports if p not in taken])[0]
        git("init", "-q", "--bare", "-b", "main", origin)
        git("clone", "-q", origin, clone)
        with open(os.path.join(clone, "calc.py"), "w") as out:
            out.write(CALC)
        git("-C", clone, "add", "calc.py")
        git("-C", clone, "-c", "user.name=perf", "-c", "user.email=perf@example.invalid", "commit", "-q", "-m", "calc")
        git("-C", clone, "push", "-q", "origin", "HEAD:main")
        daemon = subprocess.Popen([sys.executable, os.path.join(SRC, "pastor.py"), "daemon", "--hub", served.url,
                                   "--owner", "jesus", "--token-file", served.tokens_file, "--port", str(port)],
                                  stdout=subprocess.PIPE, stderr=open(os.path.join(args.folder, "daemon.log"), "w"),
                                  text=True, env={**os.environ, "PASTOR_HOME": home})
        url = f"http://127.0.0.1:{port}"
        if not daemon.stdout.readline().startswith("ready"):
            raise SystemExit("FAIL setup: the daemon did not start")
        daemon_started(url, home)
        session = {"session_id": "perf-session", "cwd": clone, "transcript_path": os.path.join(args.folder, "t.jsonl")}
        call(f"{url}/hook/session?harness=claude-code", {**session, "hook_event_name": "SessionStart"})
        caller = {"harness": "claude-code", "session": "perf-session"}
        status, task = call(f"{url}/local/pastor_task", {"caller": caller, "arguments": {"action": "create",
                                                                                          "text": "perf: edit f0 to f3"}})
        status, held = call(f"{url}/local/pastor_task", {"caller": caller, "arguments": {"action": "claim",
                                                                                          "task": task["id"]}})
        if status != 200:
            raise SystemExit(f"FAIL setup: claim answered {status}: {held}")
        made = seed(served)
        status, listed = call(f"{served.url}/v1/intents?repo={SPACE}", token=served.tokens["jesus"]["owner"])
        path = os.path.join(clone, "calc.py")

        def edit(i: int, region: str = "f") -> dict:
            return {**session, "hook_event_name": "PreToolUse", "tool_name": "Edit",
                    "tool_input": {"file_path": path, "old_string": f"def {region}{i}(x):\n    return x",
                                   "new_string": f"def {region}{i}(x):\n    return -x"}}

        read = {**session, "hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": path}}
        for i in range(FUNCTIONS):
            hook(url, home, edit(i))
        before = len(hub_ms(args.folder, "/v1/intents/request"))
        samples, decisions = [], []
        for n in range(CALLS):
            took, decision = hook(url, home, edit(n % FUNCTIONS))
            samples.append(took)
            decisions.append(decision)
        hub_side = hub_ms(args.folder, "/v1/intents/request")[before:]
        reads = [hook(url, home, read) for _ in range(SIDE_CALLS)]
        denied = [hook(url, home, edit(n % 20, "g")) for n in range(SIDE_CALLS)]
        git_ms = []
        for _ in range(SIDE_CALLS):
            began = time.perf_counter()
            guard.behind(clone, ["calc.py"], {"calc.py": []})
            git_ms.append((time.perf_counter() - began) * 1000)
        rewrite = {**session, "hook_event_name": "PreToolUse", "tool_name": "Write",
                   "tool_input": {"file_path": path, "content": CALC.replace("return x + 0", "return x - 0")}}
        writes = [hook(url, home, rewrite) for _ in range(SIDE_CALLS)]
        with open(path, "w") as out:
            out.write(CALC.replace("return x + 0", "return x - 0"))
        git("-C", clone, "-c", "user.name=perf", "-c", "user.email=perf@example.invalid", "commit", "-q", "-am", "f0")
        update = {"local_ref": "refs/heads/main", "local_sha": guard.git(clone, "rev-parse", "HEAD").strip(),
                  "remote_ref": "refs/heads/main", "remote_sha": guard.git(clone, "rev-parse", "origin/main").strip()}
        push_ms, pushes = [], []
        for _ in range(SIDE_CALLS):
            began = time.perf_counter()
            pushes.append(call(f"{url}/hook/pre-push", {"root": clone, "remote": "origin", "updates": [update]}))
            push_ms.append((time.perf_counter() - began) * 1000)
        report = {"held_intents_in_repository": len(listed["intents"]), "seeded": made,
                  "whole_file_write_hook": summary([t for t, _ in writes]),
                  "pre_push_check": summary(push_ms), "pushes_allowed": sum(p == (200, {"refused": []}) for p in pushes),
                  "edit_hook": summary(samples), "allowed": decisions.count("allow"),
                  "hub_route_intents_request": summary(hub_side) if hub_side else None,
                  "read_hook_floor": summary([t for t, _ in reads]),
                  "denied_edit_hook": summary([t for t, _ in denied]),
                  "denied": sum(d == "deny" for _, d in denied),
                  "pull_at_grant_git_check": summary(git_ms), "load_average_1m": round(os.getloadavg()[0], 2)}
    finally:
        if daemon is not None:
            daemon.terminate()
            daemon.wait(10)
            daemon.stdout.close()
        served.close()
    print(json.dumps(report, indent=1))
    ok = (report["edit_hook"]["p95_ms"] < BUDGET_MS and report["allowed"] == CALLS
          and report["held_intents_in_repository"] >= HELD and report["denied"] == SIDE_CALLS
          and report["pushes_allowed"] == SIDE_CALLS)
    print(f"{'PASS' if ok else 'FAIL'} pre-edit hook p95 {report['edit_hook']['p95_ms']} ms over {CALLS} calls with "
          f"{report['held_intents_in_repository']} held intents (budget {BUDGET_MS} ms)")
    if ok:
        shutil.rmtree(args.folder, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
