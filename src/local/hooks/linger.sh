#!/bin/sh
url=${1:-${PASTOR_DAEMON_URL:-http://127.0.0.1:8788}}
key=${3:-${PASTOR_HOME:-$HOME/.pastor}/daemon.key}
curl -sf -m 32 -X POST -H 'Content-Type: application/json' -H "@$key" --data-binary @- \
  "$url/hook/linger?harness=${2:-${PASTOR_HARNESS:-codex}}&ppid=$PPID" 2>/dev/null
exit 0
