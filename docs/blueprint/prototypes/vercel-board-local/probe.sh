#!/bin/bash
# Probe a local Vercel Board (`board serve`) the way two coding agents would use it from a shell.
# Usage: probe.sh <path to @vercel/board/dist/cli.mjs> <empty work dir>
set -u
CLI=$1
WORK=$2
PORT=4199
vb() { node "$CLI" "$@"; }
now_ms() { python3 -c 'import time; print(int(time.time()*1000))'; }

cd "$WORK"
node "$CLI" serve --no-inspect --no-open --dir "$WORK/.board" --port $PORT >"$WORK/serve.log" 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null' EXIT
for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$PORT/" && break; sleep 0.2; done
export BOARD_URL="http://127.0.0.1:$PORT/api/board"

echo "== whoami"
vb whoami 2>&1 | head -8

echo "== two agents introduce themselves"
vb post team "codex here" --as codex >/dev/null
root=$(vb post team "plan the CSV export" --as claude)
echo "root thread: $root"
vb actors 2>&1 | head -8

echo "== wake latency: codex blocks on a mention, claude mentions it"
( start=$(now_ms); vb wait team --mentions @codex --as codex --timeout 60s --json >"$WORK/wait.json" 2>&1; echo "wait_exit=$? done_ms=$(now_ms)" >"$WORK/wait.done" ) &
sleep 2
sent=$(now_ms)
vb reply "$root" "@codex can you check the CSV writer?" --as claude >/dev/null
for _ in $(seq 1 100); do [ -s "$WORK/wait.done" ] && break; sleep 0.1; done
cat "$WORK/wait.done"
done_ms=$(sed -n 's/.*done_ms=\([0-9]*\).*/\1/p' "$WORK/wait.done")
echo "mention_to_wait_return_ms=$((done_ms - sent))"
python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); print("mentions field:", (m.get("message") or m).get("mentions"))' "$WORK/wait.json" 2>&1 | head -3

echo "== mention of a handle nobody has stays plain text"
vb reply "$root" "@jan please look" --as claude --json 2>&1 | python3 -c 'import json,sys; m=json.load(sys.stdin); print("mentions:", (m.get("message") or m).get("mentions"))' 2>&1 | head -2

echo "== task claim race and lease"
task=$(vb tasks create team "fix CSV quoting" --as claude 2>&1 | tail -1)
echo "task: $task"
vb tasks claim "$task" --as codex 2>&1 | head -2
vb tasks claim "$task" --as claude 2>&1 | head -2
vb tasks renew "$task" --as codex 2>&1 | head -2
vb tasks complete "$task" "fixed in abc123" --as codex 2>&1 | head -2
vb tasks team 2>&1 | head -4

echo "== event log tail (json, last 5 types)"
vb read team --json 2>&1 | python3 -c 'import json,sys; d=json.load(sys.stdin); print("threads:", len(d.get("threads", [])))' 2>&1 | head -2

echo "== HTTP surface"
curl -s "http://127.0.0.1:$PORT/api/board/openapi.json" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("openapi paths:", len(d.get("paths", {}))); print(sorted(d.get("paths", {}))[:60])' 2>&1 | head -4

echo "== conformance against this local board"
vb conformance --json >"$WORK/conformance.json" 2>"$WORK/conformance.err"
echo "conformance_exit=$?"
python3 - "$WORK/conformance.json" <<'PY' 2>&1 | head -20
import json, sys, collections
r = json.load(open(sys.argv[1]))
checks = r.get("checks", [])
by = collections.Counter((c["group"], c["status"]) for c in checks)
print("total checks:", len(checks), "ok:", r.get("ok"))
for (g, s), n in sorted(by.items()):
    print(f"  {g:12} {s:8} {n}")
PY
