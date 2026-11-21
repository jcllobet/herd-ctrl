import ast
import json
import os
import statistics
import sys
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from pastor.local import guard
from pastor.platform import now_ms

ROOT = os.path.dirname(SRC)
TARGET = "taskboard/taskboard_core/store.py"
RESULTS = os.path.join(SRC, "tests", "budget_results.json")
EDITS, ROUNDS = 100, 3


def edit_inputs(text: str) -> list:
    lines = text.splitlines(keepends=True)
    out = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        head = f"def {node.name}("
        first = lines[node.body[0].lineno - 1]
        indent = first[:len(first) - len(first.lstrip())]
        if text.count(head) == 1:
            out.append({"old_string": head, "new_string": f"def {node.name}(extra, "})
        if text.count(first) == 1:
            out.append({"old_string": first, "new_string": f"{indent}_ = 0\n{first}"})
    path = os.path.join(ROOT, TARGET)
    return [{"file_path": path, "replace_all": False, **edit} for edit in (out * EDITS)[:EDITS]]


def hold_for(text: str) -> dict:
    names = [n.name for n in ast.parse(text).body if isinstance(n, ast.FunctionDef)][:5]
    return {"agent": "jan/claude-code#9a1", "space": "perf", "at_ms": now_ms(), "fetched_ms": now_ms(),
            "holds": [{"file": TARGET, "symbol": name, "allowed": "jesus/codex#01a1", "since_ms": now_ms(),
                       "until_ms": now_ms() + 3_600_000, "conflict": "c_1", "thread": "t_1", "state": "negotiating",
                       "step": None} for name in names]}


def one(tool_input: dict, hold: dict) -> tuple:
    start = time.perf_counter()
    edits = guard.classify_edit("Edit", tool_input, guard.read_text, root=ROOT)
    verdicts = [guard.verdict(edit, hold) for edit in edits]
    return (time.perf_counter() - start) * 1000, edits, verdicts


def p95(samples: list) -> float:
    return sorted(samples)[max(0, int(round(0.95 * len(samples))) - 1)]


def main() -> int:
    text = open(os.path.join(ROOT, TARGET), encoding="utf-8").read()
    inputs, hold = edit_inputs(text), hold_for(text)
    parse = []
    for _ in range(30):
        start = time.perf_counter()
        ast.parse(text)
        parse.append((time.perf_counter() - start) * 1000)
    rounds, kinds, denied = [], {}, 0
    for _ in range(ROUNDS):
        times = []
        for tool_input in inputs:
            ms, edits, verdicts = one(tool_input, hold)
            times.append(ms)
            for edit in edits:
                kinds[edit.kind] = kinds.get(edit.kind, 0) + 1
            denied += sum(v.decision == guard.DENY for v in verdicts)
        rounds.append(times)
    pooled = p95([ms for r in rounds for ms in r])
    print(f"{TARGET}: {len(text.splitlines())} lines, {len(inputs)} Edit inputs x {ROUNDS} rounds, "
          f"load average {os.getloadavg()[0]:.1f}")
    print(f"touches classified: {kinds}; verdicts that denied: {denied}")
    for i, r in enumerate(rounds, 1):
        print(f"round {i}: median {statistics.median(r):.2f} ms, p95 {p95(r):.2f} ms, max {max(r):.2f} ms")
    print(f"limiter: one ast.parse of the file takes median {statistics.median(parse):.2f} ms, and each edit parses twice")
    results = json.load(open(RESULTS)) if os.path.exists(RESULTS) else {}
    results.setdefault("guard-edit", {})["p95_ms"] = round(pooled, 2)
    with open(RESULTS, "w") as f:
        json.dump(results, f, indent=1, sort_keys=True)
        f.write("\n")
    print(f"guard-edit.p95_ms = {pooled:.2f} over {sum(map(len, rounds))} edits (target 10, budget 15) -> {RESULTS}")
    return 0 if pooled <= 10 else 1


if __name__ == "__main__":
    sys.exit(main())
