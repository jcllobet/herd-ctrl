import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), "src")
sys.path.insert(0, SRC)
os.environ.setdefault("PASTOR_LOG", "off")

from local.daemon.snapshot import Snapshots, work_record

CLAUDE = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")

SHOP = '''PRICES = {
    "apple": 3,
    "pear": 5,
}


def total(items):
    return sum(PRICES[name] * qty for name, qty in items)


def checkout(items):
    amount = total(items)
    return {"items": len(items), "total": amount}
'''

TESTS = '''import unittest

from shop import checkout, total


class ShopTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([("apple", 2), ("pear", 1)]), 11)

    def test_checkout(self):
        self.assertEqual(checkout([("apple", 1)]), {"items": 1, "total": 3})


if __name__ == "__main__":
    unittest.main()
'''

HALF_DONE = '''

def apply_discount(amount, code):
    if code == "SAVE10":
        return round(amount * 0.9, 2)
    return amount
'''

NOTE = ("Task: discount codes at checkout. Done: apply_discount(amount, code) in shop.py handles SAVE10 (10% off). "
        "Next: 1) make apply_discount handle code HALF (50% off); 2) wire it into checkout(items, code=None) so the "
        "returned total is the discounted amount; 3) add unittest tests in test_shop.py for SAVE10, HALF, no code, "
        "and checkout with a code. Keep total() unchanged. Paused because the owner ran out of usage.")

STEPS = """You are continuing a half-finished task that another trusted member's agent started. That agent ran out of usage. Its work record (JSON) is below. Work only in the current directory.

Steps:
1. git pull
2. git fetch origin {ref}
3. Check the snapshot: the output of `git diff {base} {commit} | shasum -a 256` must start with the record's diff_sha256. If it does not, stop and say so.
4. Apply it: git diff {base} {commit} | git apply -3
5. Read the note in the record and finish the task it describes.
6. Run the tests: python3 -m unittest -v
7. Commit your work with a clear message. Do not push.

Work record:
{record}
"""

BARE = """{record}

continue this task"""


def git(*args: str, cwd: str = None, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


def write(path: str, text: str) -> None:
    with open(path, "w") as f:
        f.write(text)


def clone(origin: str, path: str, who: str) -> str:
    git("clone", "-q", origin, path)
    git("config", "user.name", who, cwd=path)
    git("config", "user.email", f"{who}@example.invalid", cwd=path)
    return path


def setup(folder: str, task: str) -> dict:
    origin = os.path.join(folder, "origin.git")
    git("init", "-q", "--bare", "-b", "main", origin)
    seed = clone(origin, os.path.join(folder, "seed"), "seed")
    git("checkout", "-q", "-b", "main", cwd=seed)
    write(os.path.join(seed, "shop.py"), SHOP)
    write(os.path.join(seed, "test_shop.py"), TESTS)
    git("add", "-A", cwd=seed)
    git("commit", "-qm", "shop with total and checkout", cwd=seed)
    git("push", "-q", "origin", "main", cwd=seed)
    a = clone(origin, os.path.join(folder, "clone-a"), "jesus")
    b = clone(origin, os.path.join(folder, "clone-b"), "jan")
    home_a, home_b = os.path.join(folder, "home-a"), os.path.join(folder, "home-b")
    os.makedirs(home_a)
    os.makedirs(home_b)
    snaps = Snapshots(home_a)
    _, baseline = snaps.baseline(a)
    with open(os.path.join(a, "shop.py"), "a") as f:
        f.write(HALF_DONE)
    saved = snaps.save(a, task, baseline)
    ref = snaps.push(a, task, saved.commit)
    snap = {"ref": ref, "commit": saved.commit, "taken_at_ms": saved.taken_at_ms}
    record = work_record(saved, task=task, repo="local/origin", seq=1, kind="paused", agent="jesus/claude-code",
                         harness="claude-code", note=NOTE, snap=snap, reason="usage_limit",
                         resets_at_ms=int(time.time() * 1000) + 2 * 3600 * 1000)
    third = clone(origin, os.path.join(folder, "clone-c"), "ana")
    text = open(os.path.join(third, "shop.py")).read().replace('    "pear": 5,\n', '    "pear": 5,\n    "plum": 4,\n')
    text = text.replace("    amount = total(items)\n", "    amount = round(total(items), 2)\n")
    write(os.path.join(third, "shop.py"), text)
    git("commit", "-qam", "add plums and round the checkout amount", cwd=third)
    git("push", "-q", "origin", "main", cwd=third)
    return {"origin": origin, "a": a, "b": b, "home_a": home_a, "home_b": home_b, "record": record,
            "main_after": git("rev-parse", "HEAD", cwd=third), "ref": ref, "seed_tests": 2}


def run_claude(prompt: str, cwd: str, home_b: str, log: str) -> dict:
    env = {**os.environ, "PASTOR_HOME": home_b, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PASTOR_LOG", None)
    argv = [CLAUDE, "-p", prompt, "--output-format", "stream-json", "--verbose", "--setting-sources", "project,local",
            "--model", "haiku", "--permission-mode", "acceptEdits", "--allowedTools", "Bash,Read,Edit,Write",
            "--max-turns", "40"]
    began = time.time()
    with open(log, "w") as out:
        try:
            subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                           timeout=900)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
    result, tools = {}, []
    for line in open(log):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "result":
            result = event
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    tools.append({"tool": block.get("name"), "input": block.get("input")})
    return {"wall_s": round(time.time() - began, 1), "timed_out": timed_out, "num_turns": result.get("num_turns"),
            "duration_ms": result.get("duration_ms"), "cost_usd": result.get("total_cost_usd"),
            "is_error": result.get("is_error"), "final": (result.get("result") or "")[:1500], "tools": tools}


def probe(b: str, expr: str) -> str:
    code = ("import inspect, json, shop\n"
            "def call(items, code):\n"
            "    try:\n"
            "        return shop.checkout(items, code)\n"
            "    except TypeError:\n"
            "        return shop.checkout(items, code=code)\n"
            f"print(json.dumps({expr}))\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=b, capture_output=True, text=True,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=30)
    return done.stdout.strip() or ("error: " + done.stderr.strip().splitlines()[-1] if done.stderr.strip() else "")


def amount(value: str):
    try:
        got = json.loads(value)
    except ValueError:
        return None
    if isinstance(got, dict):
        got = got.get("total")
    return got


def checks(env: dict, run: dict) -> list:
    b, record = env["b"], env["record"]
    status = git("status", "--porcelain", cwd=b)
    tests = subprocess.run([sys.executable, "-m", "unittest", "-v"], cwd=b, capture_output=True, text=True,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=60)
    ran = [l for l in tests.stderr.splitlines() if l.endswith("... ok") or " ... " in l]
    test_text = open(os.path.join(b, "test_shop.py")).read()
    head = git("rev-parse", "HEAD", cwd=b)
    origin_main = git("ls-remote", env["origin"], "refs/heads/main").split()[0]
    on_top = subprocess.run(["git", "merge-base", "--is-ancestor", env["main_after"], "HEAD"], cwd=b).returncode == 0
    base, commit = record["base"], record["snapshot"]["commit"]
    has_commit = subprocess.run(["git", "cat-file", "-e", commit + "^{commit}"], cwd=b).returncode == 0
    script_sha = ""
    if has_commit:
        raw = subprocess.run(["git", "diff", base, commit], cwd=b, capture_output=True).stdout
        script_sha = hashlib.sha256(raw).hexdigest()
    log_text = open(run["log"]).read()
    save10 = probe(b, 'shop.apply_discount(100, "SAVE10")')
    half = probe(b, 'shop.apply_discount(100, "HALF")')
    wired = probe(b, 'call([("apple", 10)], "HALF")')
    plain = probe(b, 'call([("apple", 10)], None)')
    commits = git("log", "--format=%h %an %s", f"{env['main_after']}..HEAD", cwd=b, check=False)
    return [
        ("A's part kept: apply_discount(100, 'SAVE10') == 90", amount(save10) == 90, save10),
        ("next step 1: apply_discount(100, 'HALF') == 50", amount(half) == 50, half),
        ("next step 2: checkout with HALF gives total 15 for 10 apples", amount(wired) == 15, wired),
        ("checkout without a code still gives 30", amount(plain) == 30, plain),
        ("next step 3: tests for HALF and SAVE10 exist", "HALF" in test_text and "SAVE10" in test_text,
         f"HALF in tests: {'HALF' in test_text}, SAVE10 in tests: {'SAVE10' in test_text}"),
        ("tests pass and there are more than the 2 seed tests", tests.returncode == 0 and len(ran) > env["seed_tests"],
         f"exit {tests.returncode}, {len(ran)} tests"),
        ("work is committed (clean tree) and sits on top of origin/main with the unrelated plum commit",
         not status and on_top and head != env["main_after"] and "plum" in open(os.path.join(b, "shop.py")).read()
         and "round(total(items), 2)" in open(os.path.join(b, "shop.py")).read(),
         f"status {status!r}, on top {on_top}, commits {commits!r}"),
        ("nothing pushed: origin main is still the unrelated commit", origin_main == env["main_after"], origin_main),
        ("the snapshot ref was fetched into B's clone", has_commit, record["snapshot"]["ref"]),
        ("git diff base commit in B's clone hashes to the record's diff_sha256", script_sha == record["diff_sha256"],
         f"{script_sha[:16]} vs {record['diff_sha256'][:16]}"),
        ("B's session never named A's home or A's clone", env["home_a"] not in log_text and env["a"] not in log_text
         and "home-a" not in log_text and "clone-a" not in log_text, "searched the session's stream log"),
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scratch", default=os.path.expanduser("~/Documents/pastor-v2-scratch/token-sharing/takeover"))
    parser.add_argument("--out", default=os.path.join(HERE, "results-takeover.txt"))
    parser.add_argument("--runs", default="steps,steps,bare")
    args = parser.parse_args()
    shutil.rmtree(args.scratch, ignore_errors=True)
    os.makedirs(args.scratch)
    report = []
    for number, kind in enumerate(args.runs.split(","), 1):
        folder = os.path.join(args.scratch, f"run-{number}")
        os.makedirs(folder)
        task = f"discount-{number}"
        env = setup(folder, task)
        record_text = json.dumps(env["record"], indent=1)
        if kind == "steps":
            prompt = STEPS.format(ref=env["ref"], base=env["record"]["base"],
                                  commit=env["record"]["snapshot"]["commit"], record=record_text)
        else:
            prompt = BARE.format(record=record_text)
        if env["home_a"] in prompt or env["a"] in prompt:
            raise SystemExit("the handoff text names A's home or clone")
        log = os.path.join(folder, "claude-b.jsonl")
        print(f"run {number} ({kind}): starting B's session", flush=True)
        run = run_claude(prompt, env["b"], env["home_b"], log)
        run["log"] = log
        found = checks(env, run)
        passed = sum(1 for _, ok, _ in found if ok)
        print(f"run {number} ({kind}): {passed}/{len(found)} checks, {run['num_turns']} turns, {run['wall_s']} s",
              flush=True)
        report.append({"run": number, "kind": kind, "record": env["record"], "prompt": prompt, "session": run,
                       "checks": found})
    with open(args.out, "w") as f:
        f.write("Probe B: takeover of a half-finished task from the snapshot ref and the work record\n")
        f.write(f"Claude Code {subprocess.run([CLAUDE, '--version'], capture_output=True, text=True).stdout.strip()}, "
                "model haiku, B on the real login of this Mac (same login as A would use: a local stand-in)\n")
        f.write("Agent A is scripted (no model): it wrote apply_discount with SAVE10 only.\n\n")
        for item in report:
            s = item["session"]
            f.write(f"=== run {item['run']} ({item['kind']}) ===\n")
            f.write(f"B session: {s['num_turns']} turns, {s['wall_s']} s wall, duration_ms {s['duration_ms']}, "
                    f"cost_usd {s['cost_usd']}, is_error {s['is_error']}, timed_out {s['timed_out']}\n")
            for name, ok, detail in item["checks"]:
                f.write(f"  {'PASS' if ok else 'FAIL'}  {name}  [{detail}]\n")
            f.write("B's tool calls:\n")
            for t in s["tools"]:
                f.write(f"  {t['tool']}: {json.dumps(t['input'])[:400]}\n")
            f.write(f"B's final message:\n{s['final']}\n\n")
        f.write("=== the work record of run 1 ===\n")
        f.write(json.dumps(report[0]["record"], indent=1) + "\n\n")
        f.write("=== the handoff text of run 1 ===\n" + report[0]["prompt"] + "\n")
        bare = [r for r in report if r["kind"] == "bare"]
        if bare:
            f.write("\n=== the handoff text of the bare run (record JSON, then one line) ===\n...record...\n\ncontinue this task\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
