#!/bin/sh
# usage: t3wake.sh <base-dir> <repo> <thread> <out>
B=$1; REPO=$2; T=$3; OUT=$4
cd "$REPO"
ts() { python3 -c 'import time;print(round(time.time(),2))'; }
echo "idle_start $(ts)" >> $OUT
sleep 60
a=$(ts); t3 thread send --base-dir $B --wait "$T" "Reply with exactly PONG and nothing else." > $OUT.idle 2>&1; echo "idle_send $a done $(ts) exit $?" >> $OUT
a=$(ts); t3 thread send --base-dir $B "$T" "Use the shell to run: sleep 25; then reply with exactly DONE1." > $OUT.busy1 2>&1; echo "busy1_sent $a ack $(ts) exit $?" >> $OUT
sleep 3
a=$(ts); t3 thread send --base-dir $B --wait "$T" "Reply with exactly DONE2." > $OUT.busy2 2>&1; echo "busy2_send $a done $(ts) exit $?" >> $OUT
t3 thread show --base-dir $B --json --messages 12 "$T" > $OUT.show 2>&1
