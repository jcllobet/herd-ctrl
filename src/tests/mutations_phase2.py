import os
import re
import subprocess
import sys
import tempfile

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
cases = [
 ("replay gives two receipts", "hub/delivery/__init__.py",
  'if board_message.get("task") or tx.execute("SELECT 1 FROM messages WHERE board_id = ?", (board_id,)).fetchone():',
  'if board_message.get("task"):',
  "tests.test_follower.FollowerTest.test_replaying_the_same_board_events_gives_one_receipt"),
 ("write accepted on token alone (Task-tokenonly)", "hub/board/tasks.py",
  'return (row["state"] in chart.RUNNING and row["controller"] == agent and row["claim_hash"] is not None\n            and hmac.compare_digest(row["claim_hash"], _hash(claim)))',
  'return row["claim_hash"] is not None and hmac.compare_digest(row["claim_hash"], _hash(claim))',
  "tests.test_flow_task_claim.StrictWriteTest.test_a_stale_claim_cannot_write_to_a_completed_task"),
 ("check-in without a record accepted", "hub/board/tasks.py",
  '''        raise PastorError("record_required", "a check-in, completion or pause needs a work record",
                          "Send {\\"claim\\", \\"record\\"} with a pastor.work_record@1 record.")''',
  '''        return {"task": view(_move(tx, _held(tx, caller, task, claim), "CHECKIN", caller.agent))}''',
  "tests.test_flow_work_record.RecordFlowTest.test_a_check_in_without_a_record_is_refused"),
 ("lapsed lease returns the task to ready", "hub/board/chart.py",
  'STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "paused", "MEMBER_REMOVED": "paused"}',
  'STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "ready", "MEMBER_REMOVED": "paused"}',
  "tests.test_flow_task_claim.WatcherTest.test_a_lapsed_lease_pauses_the_task_with_a_record_instead_of_making_it_ready"),
 ("oversize record accepted", "contract/records.py",
  "    if diff > INLINE_DIFF_BYTES:", "    if False:",
  "tests.test_flow_work_record.RecordFlowTest.test_an_oversize_record_is_refused_at_the_hub"),
 ("claim skips repository access", "hub/board/tasks.py",
  "    _check_reader(tx, caller, row)\n    if row[\"state\"] != chart.INITIAL:", "    if row[\"state\"] != chart.INITIAL:",
  "tests.test_flow_task_claim.ClaimTest.test_a_claim_is_refused_when_the_owner_cannot_read_the_repository"),
 ("removed member's task keeps running", "hub/board/tasks.py",
  "network.on_removed(_member_removed)", "",
  "tests.test_flow_task_claim.WatcherTest.test_removing_the_controllers_owner_pauses_the_task"),
]
survived = 0
for name, path, old, new, test in cases:
    original = open(path).read()
    assert original.count(old) == 1, (name, original.count(old))
    open(path, "w").write(original.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "unittest", test], capture_output=True, text=True, env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
        tail = [l for l in r.stderr.splitlines() if re.match(r"^\w*(Error|Exception)\b|^FAIL|^OK", l)]
        survived += r.returncode == 0
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])}")
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *[c[4] for c in cases]], capture_output=True, text=True,
                   env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
