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
 ("a task shows to a member who cannot read its repository", "hub/board/tasks.py",
  "    _check_reader(tx, caller, row)\n    return view(row)", "    return view(row)", "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("work records show to a member who cannot read the repository", "hub/board/tasks.py",
  "    _check_reader(tx, caller, row)\n    found = []", "    found = []", "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("a thread shows to a member who cannot read its repository", "hub/delivery/threads.py",
  "        if reason:\n            raise PastorError(\"forbidden\", f\"cannot show", "        if False:\n            raise PastorError(\"forbidden\", f\"cannot show",
  "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("pastor_status previews what the agent may no longer read", "hub/mcp/__init__.py",
  "        events = [event for event in events if delivery.may_stream(tx, ctx.caller, event)]\n", "", "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("pastor_status lists held tasks in a repository the owner cannot read", "hub/board/tasks.py",
  "for row in rows if network.refusal(tx, [caller.owner], row[\"space\"]) is None]", "for row in rows]", "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("a controller who lost access keeps writing to the task", "hub/board/tasks.py",
  "    _check_reader(tx, caller, row)\n    if not holds(", "    if not holds(",
  "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("the inbox shows a held message to a recipient who lost access", "hub/delivery/__init__.py",
  "        reason = _refusal(tx, held.sender, held.recipient, held.space, json.loads(row[\"body\"])[\"sent_ms\"])\n        if reason:\n            if held.state == SENT:",
  "        reason = held.state == SENT and _refusal(tx, held.sender, held.recipient, held.space, json.loads(row[\"body\"])[\"sent_ms\"])\n        if reason:\n            if held.state == SENT:",
  "tests.test_flow_task_claim.ClaimTest.test_a_member_who_cannot_read_the_repository_reads_no_task_thread_or_record_through_any_route"),
 ("a board message reaches every party", "hub/delivery/__init__.py",
  "    found = named + (", "    found = [p[\"agent\"] for p in participants(tx, thread) if p[\"role\"] == \"party\"] + named + (",
  "tests.test_follower.FollowerTest.test_a_message_from_another_board_client_reaches_the_agents_it_mentions_and_the_controller_only"),
 ("a board message skips the task's controller", "hub/delivery/__init__.py",
  "    found = named + ([controller[\"controller\"]] if controller is not None and controller[\"controller\"] else [])",
  "    found = named",
  "tests.test_follower.FollowerTest.test_a_message_from_another_board_client_reaches_the_agents_it_mentions_and_the_controller_only"),
 ("a board post as the hub's profile passes for the hub", "hub/delivery/__init__.py",
  "    return None if identity == HUB else identity", "    return identity",
  "tests.test_follower.FollowerTest.test_a_board_author_is_known_only_by_a_profile_the_hub_gave_to_one_member_identity"),
 ("two identities share one board profile", "hub/registry/__init__.py",
  "        name = f\"{name[:23]}-{hashlib.sha256(identity.encode()).hexdigest()[:8]}\"", "        pass",
  "tests.test_follower.FollowerTest.test_a_board_author_is_known_only_by_a_profile_the_hub_gave_to_one_member_identity"),
 ("a new profile ignores identities that have not written yet", "hub/registry/__init__.py",
  "    if name in taken:", "    if name in {row[\"board_profile\"] for row in tx.execute(\"SELECT board_profile FROM agents\")}:",
  "tests.test_follower.FollowerTest.test_a_board_author_is_known_only_by_a_profile_the_hub_gave_to_one_member_identity"),
 ("a removed member's stream stays open", "hub/api/__init__.py",
  "        if registry.authenticate(tx, token) != ctx.caller:\n            return None\n", "",
  "tests.test_network.NetworkTest.test_a_removed_members_open_streams_end_and_nothing_more_reaches_them"),
 ("the stream skips the repository check", "hub/delivery/__init__.py",
  " or not network.can_read(tx, caller.owner, event[\"space\"]):", ":",
  "tests.test_network.NetworkTest.test_a_member_who_loses_access_sees_no_more_events_of_that_repository"),
 ("a phase 2 event type is not listed", "hub/delivery/__init__.py",
  "    \"record.posted\",\n", "",
  "tests.test_network.NetworkTest.test_every_contract_event_type_streams_to_a_reader_and_an_unknown_type_does_not"),
 ("an unlisted event type streams", "hub/delivery/__init__.py",
  "    if event[\"type\"] not in REPOSITORY_EVENTS or not", "    if not",
  "tests.test_network.NetworkTest.test_every_contract_event_type_streams_to_a_reader_and_an_unknown_type_does_not"),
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
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}")
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *[c[4] for c in cases]], capture_output=True, text=True,
                   env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
