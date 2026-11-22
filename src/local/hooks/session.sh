#!/bin/sh
. "${0%/*}/lib.sh"
call 1 "$url/hook/session?harness=${2:-${PASTOR_HARNESS:-claude-code}}&ppid=$PPID" >/dev/null
[ $? = 1 ] && exit 1
exit 0
