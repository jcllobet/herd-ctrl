#!/bin/sh
. "${0%/*}/lib.sh"
input=$(cat)
printf '%s' "$input" | call 1 "$url/hook/statusline?harness=${2:-claude-code}&ppid=$PPID" >/dev/null
[ -n "$4" ] && printf '%s' "$input" | sh -c "$4"
exit 0
