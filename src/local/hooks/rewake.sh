#!/bin/sh
url=${1:-${PASTOR_DAEMON_URL:-http://127.0.0.1:8788}}
key=${3:-${PASTOR_HOME:-$HOME/.pastor}/daemon.key}
m=$(curl -sf -m 86400 -X POST -H 'Content-Type: application/json' -H "@$key" --data-binary @- \
  "$url/hook/wait?harness=${2:-${PASTOR_HARNESS:-claude-code}}&ppid=$PPID" 2>/dev/null) || exit 0
[ -n "$m" ] || exit 0
printf '%s\n' "$m" >&2
exit 2
