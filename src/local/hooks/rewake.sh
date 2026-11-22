#!/bin/sh
. "${0%/*}/lib.sh"
m=$(call 86400 "$url/hook/wait?harness=${2:-${PASTOR_HARNESS:-claude-code}}&ppid=$PPID")
case $? in
  0) ;;
  1) exit 1 ;;
  *) exit 0 ;;
esac
[ -n "$m" ] || exit 0
printf '%s\n' "$m" >&2
exit 2
