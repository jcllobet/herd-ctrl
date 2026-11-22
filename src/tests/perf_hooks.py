import http.client
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from local.daemon.client import KEY_HEADER, key_file, read_key
from tests.fake_hub import FakeHub

RUNS = 30
HUNG_RUNS = 5
HOOKS = os.path.join(SRC, "local", "hooks")
RESULTS = os.path.join(SRC, "tests", "budget_results.json")


def summary(samples):
    ordered = sorted(samples)
    p95 = ordered[max(0, int(round(0.95 * len(ordered))) - 1)]
    return {"n": len(ordered), "median_ms": round(statistics.median(ordered), 2), "p95_ms": round(p95, 2),
            "min_ms": round(ordered[0], 2), "max_ms": round(ordered[-1], 2)}


def http_hook(port, body, key):
    began = time.perf_counter()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("POST", "/hook/post-tool?harness=claude-code", body=body,
                       headers={"Content-Type": "application/json", KEY_HEADER: key})
    answer = json.loads(connection.getresponse().read())
    connection.close()
    return (time.perf_counter() - began) * 1000, answer


def script(name, url, body, key, harness="codex"):
    began = time.perf_counter()
    done = subprocess.run([os.path.join(HOOKS, name), url, harness, key], input=body, capture_output=True, timeout=10)
    return (time.perf_counter() - began) * 1000, done


def main():
    hub = FakeHub()
    home = tempfile.mkdtemp()
    work = tempfile.mkdtemp()
    transcript = os.path.join(work, "t.jsonl")
    open(transcript, "w").close()
    env = {"PATH": os.environ["PATH"], "PASTOR_HOME": home}
    daemon = subprocess.Popen([sys.executable, os.path.join(SRC, "pastor.py"), "daemon", "--hub", hub.url,
                               "--owner", "jan", "--token-file", hub.tokens_file(os.path.join(home, "tokens.json")),
                               "--port", "0", "--space", "demo"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True)
    hung = socket.socket()
    try:
        url = daemon.stdout.readline().split()[1]
        port = int(url.rsplit(":", 1)[1])
        claude = json.dumps({"session_id": "perf-claude", "transcript_path": transcript, "cwd": work,
                             "hook_event_name": "PostToolUse", "tool_name": "Bash",
                             "tool_input": {"command": "ls -la"}, "tool_response": {"stdout": "x" * 2000}}).encode()
        codex = json.dumps({"session_id": "perf-codex", "cwd": work, "hook_event_name": "PreToolUse",
                            "turn_id": "t1", "tool_name": "shell", "tool_input": {"command": ["ls"]}}).encode()
        key = read_key(key_file(home))
        http_hook(port, claude, key)
        agent = hub.wait_for(lambda: next(iter(hub.cards), None))
        samples = {"http-empty": [], "http-deliver": [], "pre-sh": [], "claude-pre-sh": [], "claude-post-sh": [],
                   "claude-post-sh-deliver": []}
        pre = claude.replace(b'"PostToolUse"', b'"PreToolUse"')
        for _ in range(RUNS):
            took, answer = http_hook(port, claude, key)
            assert answer == {}, answer
            samples["http-empty"].append(took)
            sent = hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "perf message")
            hub.wait_for(lambda: _queued(port, key))
            took, answer = http_hook(port, claude, key)
            assert sent["id"] in answer["hookSpecificOutput"]["additionalContext"], answer
            samples["http-deliver"].append(took)
            with open(transcript, "a") as out:
                out.write(json.dumps({"context": answer["hookSpecificOutput"]["additionalContext"]}) + "\n")
            took, done = script("pre.sh", url, codex, key_file(home))
            assert done.returncode == 0 and json.loads(done.stdout) == {}, done
            samples["pre-sh"].append(took)
            took, done = script("pre.sh", url, pre, key_file(home), "claude-code")
            assert done.returncode == 0 and json.loads(done.stdout) == {}, done
            samples["claude-pre-sh"].append(took)
            took, done = script("post.sh", url, claude, key_file(home), "claude-code")
            assert done.returncode == 0 and json.loads(done.stdout) == {}, done
            samples["claude-post-sh"].append(took)
            sent = hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "perf message by script")
            hub.wait_for(lambda: _queued(port, key))
            took, done = script("post.sh", url, claude, key_file(home), "claude-code")
            context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
            assert sent["id"] in context, done
            samples["claude-post-sh-deliver"].append(took)
            with open(transcript, "a") as out:
                out.write(json.dumps({"context": context}) + "\n")
        hung.bind(("127.0.0.1", 0))
        hung.listen(64)
        hung_url = "http://127.0.0.1:%d" % hung.getsockname()[1]
        giving_up = []
        for _ in range(HUNG_RUNS):
            for name in ("pre.sh", "post.sh"):
                took, done = script(name, hung_url, codex, key_file(home))
                assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), done
                giving_up.append(took)
    finally:
        daemon.terminate()
        daemon.wait(10)
        daemon.stdout.close()
        hung.close()
        hub.close()
    report = {name: summary(values) for name, values in samples.items()}
    report["hung"] = summary(giving_up)
    report["load_average_1m"] = round(os.getloadavg()[0], 2)
    print(json.dumps(report, indent=1))
    try:
        with open(RESULTS) as file:
            results = json.load(file)
    except (OSError, ValueError):
        results = {}
    results["deliver-into-session"] = {**results.get("deliver-into-session", {}),
                                       "p95_ms": report["http-deliver"]["p95_ms"]}
    results["hook-scripts"] = {"http_empty_p95_ms": report["http-empty"]["p95_ms"],
                               "pre_sh_p95_ms": report["pre-sh"]["p95_ms"],
                               "claude_pre_sh_p95_ms": report["claude-pre-sh"]["p95_ms"],
                               "claude_post_sh_p95_ms": report["claude-post-sh"]["p95_ms"],
                               "claude_post_sh_deliver_p95_ms": report["claude-post-sh-deliver"]["p95_ms"],
                               "hung_give_up_max_ms": report["hung"]["max_ms"], "runs": RUNS}
    with open(RESULTS, "w") as out:
        json.dump(results, out, indent=1)
    failures = [f"{name} p95 {report[name]['p95_ms']} ms > {limit} ms" for name, limit in
                (("http-deliver", 10), ("http-empty", 10), ("pre-sh", 20), ("claude-pre-sh", 20), ("claude-post-sh", 20),
                 ("claude-post-sh-deliver", 25)) if report[name]["p95_ms"] > limit]
    if report["hung"]["max_ms"] > 1500:
        failures.append(f"a hung daemon held a hook {report['hung']['max_ms']} ms")
    for failure in failures:
        print("OVER:", failure)
    return 1 if failures else 0


def _queued(port, key):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", "/status", headers={KEY_HEADER: key})
    status = json.loads(connection.getresponse().read())
    connection.close()
    return any(s["unread"] for s in status["sessions"])


if __name__ == "__main__":
    sys.exit(main())
