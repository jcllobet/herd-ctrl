#!/bin/sh
. "${0%/*}/lib.sh"
call 1 "$url/hook/post-tool?harness=${2:-${PASTOR_HARNESS:-codex}}&ppid=$PPID"
[ $? = 1 ] && exit 1
exit 0
