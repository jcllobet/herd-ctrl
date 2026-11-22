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
  "tests.test_flow_work_record.RecordFlowTest.test_a_check_in_or_completion_without_a_record_is_refused"),
 ("lapsed lease returns the task to ready", "hub/board/chart.py",
  'STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "paused", "MEMBER_REMOVED": "paused"}',
  'STOPS = {"PAUSE": "paused", "LEASE_LAPSED": "ready", "MEMBER_REMOVED": "paused"}',
  "tests.test_flow_task_claim.WatcherTest.test_a_lapsed_lease_pauses_the_task_with_a_record_instead_of_making_it_ready"),
 ("a diff over 32 KiB accepted", "contract/records.py",
  "    if diff > INLINE_DIFF_BYTES:", "    if False:",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused"),
 ("removed member's task keeps running", "hub/board/tasks.py",
  "network.on_access_lost(_member_removed)", "",
  "tests.test_flow_task_claim.WatcherTest.test_removing_the_controllers_owner_pauses_the_task"),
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
  "        if registry.authenticate(tx, token) != ctx.caller or network.refused(tx, ctx.caller, ctx.repo):\n            return None\n", "",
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
 ("records read from any message whose attachment is named like one", "hub/board/tasks.py",
  "    for indexed in tx.execute(\"SELECT seq, attachment, sha256 FROM work_records WHERE task = ? ORDER BY seq\", (task,)):\n"
  "        content = delivery.call(tx, \"attachment\", indexed[\"attachment\"])\n",
  "    root = delivery.thread_view(tx, task)[\"board_root\"]\n"
  "    for content in [delivery.call(tx, \"attachment\", a[\"id\"]) for m in delivery.call(tx, \"read_thread\", root)[\"replies\"]\n"
  "                    for a in m.get(\"attachments\") or [] if a[\"name\"].startswith(\"work_record-\")]:\n"
  "        indexed = {\"sha256\": hashlib.sha256(content).hexdigest(), \"seq\": 0}\n",
  "tests.test_flow_work_record.RecordFlowTest.test_only_records_the_hub_posted_are_read_back"),
 ("the summary block is not fitted to a Board message", "hub/board/tasks.py",
  "    while len(_board_text(shown)) > BOARD_TEXT and shown[\"files\"]:", "    while False:",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused"),
 ("a record over 64 KiB accepted", "contract/records.py", "    if size > RECORD_BYTES:", "    if False:",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused"),
 ("a record at exactly 64 KiB refused", "contract/records.py", "    if size > RECORD_BYTES:", "    if size >= RECORD_BYTES:",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused"),
 ("more than 200 files accepted", "contract/schemas/work_record@1.schema.json",
  '"files": {\n      "type": "array",\n      "maxItems": 200,', '"files": {\n      "type": "array",\n      "maxItems": 2000,',
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused"),
 ("completion with a result needs no record", "hub/board/tasks.py",
  "    if not isinstance(record, dict):\n        raise PastorError(\"record_required\",",
  "    if not isinstance(record, dict) and result is not None:\n        row = _held(tx, caller, task, claim)\n"
  "        delivery.call(tx, \"complete\", row[\"board_task\"], row[\"board_epoch\"], row[\"board_token\"], result=result)\n"
  "        return {\"task\": view(_move(tx, row, \"COMPLETE\", caller.agent, result=result, board_epoch=None, "
  "board_token=None, board_until_ms=None))}\n    if not isinstance(record, dict):\n        raise PastorError(\"record_required\",",
  "tests.test_flow_work_record.RecordFlowTest.test_a_check_in_or_completion_without_a_record_is_refused"),
 ("a record's agent is not checked", "hub/board/tasks.py", '("agent", caller.agent),\n', "\n",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_names_its_own_task_repository_writer_and_next_seq"),
 ("a record's task and repository are not checked", "hub/board/tasks.py",
  '(("task", row["id"]), ("repo", row["space"]), ', "(",
  "tests.test_flow_work_record.RecordFlowTest.test_a_record_names_its_own_task_repository_writer_and_next_seq"),
 ("a path outside the repository accepted", "contract/records.py", "    _check_paths(record)\n    return record", "    return record",
  "tests.test_flow_work_record.RecordShapeTest.test_a_path_outside_the_repository_is_refused"),
 ("a retried check-in posts again", "hub/board/tasks.py",
  "id=f\"wr-{row['id']}-{record['seq']}-{key}\"", "id=None",
  "tests.test_flow_work_record.RecordFlowTest.test_a_check_in_retried_after_board_failed_halfway_is_posted_once"),
 ("a retried check-in indexes its own record, not the one that landed", "hub/board/tasks.py",
  "    if landed != uploaded[\"id\"]:", "    if False:",
  "tests.test_flow_work_record.RecordFlowTest.test_a_check_in_retried_after_board_failed_halfway_is_posted_once"),
 ("a send reads ahead only message events (the D4 wedge)", "hub/board/__init__.py",
  "            dispatch(tx, event)\n", "            if until is None or event.get(\"type\") == \"message.posted\":\n                dispatch(tx, event)\n",
  "tests.test_follower.FollowerTest.test_a_reply_read_ahead_by_a_send_waits_for_its_task_to_be_followed"),
 ("an event the follower cannot take stops the follower", "hub/board/__init__.py",
  "    except Exception as exc:\n        if isinstance(exc, PastorError)", "    except PastorError as exc:\n        if isinstance(exc, PastorError)",
  "tests.test_follower.FollowerTest.test_an_event_the_follower_cannot_take_is_parked_in_view_and_later_ones_still_arrive"),
 ("a Board outage while following parks the event for good", "hub/board/__init__.py",
  "        if isinstance(exc, PastorError) and exc.code == \"board_unavailable\":\n            raise\n", "",
  "tests.test_follower.FollowerTest.test_board_going_away_while_following_parks_nothing_and_the_event_arrives_later"),
 ("park resets the record count", "hub/board/tasks.py",
  '_move(tx, row, "PARK_DEADLINE", HUB, board_epoch=None', '_move(tx, row, "PARK_DEADLINE", HUB, record_seq=0, board_epoch=None',
  "tests.test_flow_task_claim.WatcherTest.test_a_paused_task_goes_back_on_the_board_at_its_park_deadline"),
 ("the Board token is read once", "boardlink/__init__.py",
  "            if exc.status != 401 or self._token_file is None:", "            if True:",
  "tests.test_boardlink.FakeBoardContract.test_a_token_rotated_in_its_file_is_read_again_when_board_answers_unauthorized"),
 ("a hosted agent's claim is lost when the hub restarts", "pastor.py",
  "    db.board = Board.from_token_file(args.board_url, args.board_token_file)\n",
  "    db.board = Board.from_token_file(args.board_url, args.board_token_file)\n"
  "    __import__(\"sqlite3\").connect(db.path, isolation_level=None).execute(\"DELETE FROM tool_claims\")\n",
  "tests.test_flow_serve.ServeFlowTest.test_a_hosted_agents_task_claim_survives_a_hub_restart"),
 ("the daemon keeps claims in memory only", "local/daemon/state.py",
  "                     \"claims\": {agent: held for agent, held in self.claims.items() if held}}", "}",
  "tests.test_daemon.HubLinkTest.test_a_task_claim_survives_a_daemon_restart_and_never_reaches_the_agent"),
 ("the daemon redacts a diff instead of refusing it", "local/daemon/local_api.py",
  "    if isinstance(diff, str) and redact(diff) != diff:", "    if False:",
  "tests.test_daemon.HubLinkTest.test_a_record_whose_diff_holds_a_secret_is_refused_before_it_leaves_the_laptop"),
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
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}", flush=True)
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *dict.fromkeys(c[4] for c in cases)], capture_output=True, text=True,
                   env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
