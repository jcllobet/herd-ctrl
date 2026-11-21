#!/bin/sh
B=$1; REPO=$2; T=$3; OUT=$4
cd "$REPO"
ts() { python3 -c 'import time;print(round(time.time(),2))'; }
a=$(ts); t3 thread send --base-dir $B "$T" "Run this exact shell command in the foreground and wait for it: python3 -c 'import time; time.sleep(20); print(\"slept\")'  Then reply with exactly DONE1." > $OUT.b1 2>&1; echo "b1_sent $a ack $(ts) exit $?" >> $OUT
sleep 6
t3 thread show --base-dir $B --json --messages 1 "$T" | python3 -c "import sys,json;t=json.load(sys.stdin)['thread'];print('status_at_b2', t['status'], t['activeRunId'])" >> $OUT
a=$(ts); t3 thread send --base-dir $B --wait "$T" "Reply with exactly DONE2." > $OUT.b2 2>&1; echo "b2_send $a done $(ts) exit $?" >> $OUT
t3 thread show --base-dir $B --json --messages 6 "$T" > $OUT.show 2>&1
