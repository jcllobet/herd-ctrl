#!/bin/bash
# Mention latency with the full person/profile handle, five runs.
# Usage: probe-mention.sh <path to @vercel/board/dist/cli.mjs> <empty work dir>
set -u
CLI=$1; WORK=$2; PORT=4198
vb() { node "$CLI" "$@"; }
now_ms() { python3 -c 'import time; print(int(time.time()*1000))'; }
cd "$WORK"
node "$CLI" serve --no-inspect --no-open --dir "$WORK/.board" --port $PORT >"$WORK/serve.log" 2>&1 &
SERVER=$!; trap 'kill $SERVER 2>/dev/null' EXIT
for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$PORT/" && break; sleep 0.2; done
export BOARD_URL="http://127.0.0.1:$PORT/api/board"
me=$(vb whoami | head -1 | cut -d' ' -f1)
vb post team "codex here" --as codex >/dev/null
root=$(vb post team "plan the CSV export" --as claude)
for i in 1 2 3 4 5; do
  rm -f "$WORK/done"
  last=$(vb read team --json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("cursor") or "")')
  ( vb wait team --mentions "@$me/codex" --as codex --timeout 30s --json >"$WORK/w$i.json" 2>&1; echo "$? $(now_ms)" >"$WORK/done" ) &
  sleep 1.5
  sent=$(now_ms)
  vb reply "$root" "@$me/codex run $i: can you check the CSV writer?" --as claude >/dev/null
  for _ in $(seq 1 300); do [ -s "$WORK/done" ] && break; sleep 0.05; done
  read code done_ms <"$WORK/done"
  echo "run $i exit=$code send_to_wait_return_ms=$((done_ms - sent)) mentions=$(python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); print([x.get("handle", x) if isinstance(x, dict) else x for x in (m.get("message") or m).get("mentions") or []])' "$WORK/w$i.json" 2>&1 | head -1)"
done
echo "== reply cost alone (node start + HTTP), 3 runs"
for i in 1 2 3; do s=$(now_ms); vb reply "$root" "timing $i" --as claude >/dev/null; echo "reply_cli_ms=$(( $(now_ms) - s ))"; done
