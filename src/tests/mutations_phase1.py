import os
import re
import subprocess
import sys
import tempfile

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TABLE = "tests.test_network.NetworkTest.test_no_route_serves_a_repository_to_a_member_who_lost_it"
REACH = "tests.test_follower.FollowerTest.test_a_board_message_reaches_only_agents_registered_in_its_repository"
SUGGEST = "tests.test_flow_suggest."
SUBMIT = SUGGEST + "SubmitTest.test_who_submits_what_to_which_repository_decides_its_state_and_who_hears_of_it"
DECIDE = (SUGGEST + "DecideTest.test_only_a_person_who_reads_the_repository_accepts_or_declines_and_the_submitter_"
          "hears_once")
MOVES = (SUGGEST + "BoardMoveTest.test_a_board_move_is_followed_only_from_a_reader_or_a_submitter_withdrawing_or_"
         "resubmitting")
COLLIDE = "tests.test_follower.FollowerTest.test_two_repositories_whose_channel_names_collide_each_get_their_own_channel"
EDIT = "tests.test_follower.FollowerTest.test_a_board_edit_or_delete_reaches_the_hubs_copy"
MESSAGE = ("tests.test_follower.FollowerTest.test_a_message_from_another_board_client_reaches_the_agents_it_mentions_and_"
           "the_controller_only")
LIMITS = ("tests.test_flow_work_record.RecordFlowTest.test_a_record_at_the_contract_limits_is_accepted_and_one_past_"
          "them_is_refused")
OWN = "tests.test_network.NetworkTest.test_an_own_route_acting_on_another_repositorys_resource_answers_as_for_an_unknown_id"
cases = [
 ("the central check is gone", "hub/network/__init__.py",
  "    if reason:\n        raise PastorError(\"forbidden\", f\"{ctx.caller.agent} is refused",
  "    if False:\n        raise PastorError(\"forbidden\", f\"{ctx.caller.agent} is refused", TABLE),
 ("the repository a request names is not checked", "hub/network/__init__.py",
  "            reason = gate(tx, ctx.caller, repo)\n", "", TABLE),
 ("an agent token is not bound to its repository", "hub/network/__init__.py",
  "(SPACE, caller.space or repo)", "(SPACE, repo)", TABLE),
 ("an agent token leaves its repository", "hub/network/__init__.py",
  "    if caller.space not in (None, repo) and repo != SPACE:", "    if False:", OWN),
 ("pastor_task skips the gate", "hub/mcp/__init__.py",
  "    ctx, body = network.enter(ctx._replace(query=query), route, lambda: body)",
  "    ctx = ctx._replace(query=query, repo=ctx.caller.space)", OWN),
 ("a thread loads from any repository", "hub/delivery/threads.py",
  "FROM threads WHERE id = ? AND space = ?\",\n                     (thread, space))",
  "FROM threads WHERE id = ? AND ? IS NOT NULL\",\n                     (thread, space))", OWN),
 ("a decision loads from any repository", "hub/decisions/__init__.py",
  "IN_SPACE = \"thread IN (SELECT id FROM threads WHERE space = ?)\"", "IN_SPACE = \"? IS NOT NULL\"", OWN),
 ("a replayed id is not checked against its repository and sender", "hub/delivery/__init__.py",
  "    if (row[\"space\"], row[\"sender\"]) != (caller.space, caller.agent):", "    if False:", OWN),
 ("a message loads from any repository", "hub/delivery/__init__.py",
  "FROM messages WHERE id = ? AND space = ?\", (message, space))",
  "FROM messages WHERE id = ? AND ? IS NOT NULL\", (message, space))", OWN),
 ("a receipt is found in any repository", "hub/delivery/__init__.py",
  "f\"(m.space = ? OR {OWN_ASKS}) ORDER BY r.recipient", "f\"(? IS NOT NULL OR {OWN_ASKS}) ORDER BY r.recipient", OWN),
 ("the inbox reads every repository", "hub/delivery/__init__.py",
  "    where, args = [\"r.recipient IN (?, ?)\", f\"(m.space = ? OR {OWN_ASKS})\"]",
  "    where, args = [\"r.recipient IN (?, ?)\", f\"(? IS NOT NULL OR {OWN_ASKS})\"]", OWN),
 ("the inbox takes a thread of another repository", "hub/delivery/__init__.py",
  "        threads.thread_row(tx, thread, caller.space)\n", "", OWN),
 ("an id in an unreadable repository answers unlike an unknown id", "hub/network/__init__.py",
  "            if reason and isinstance(named, Located):\n                raise named.missing\n", "", OWN),
 ("an agent id moves to another repository", "hub/registry/__init__.py",
  "    if before is not None and before[\"space\"] != card.get(\"space\"):", "    if False:", OWN),
 ("an agent registers in the network space", "hub/registry/__init__.py",
  "    if not space or space == NETWORK:", "    if not space:",
  "tests.test_registry.RegistryTest.test_an_agent_id_stays_in_the_one_repository_it_first_registered_in"),
 ("a new route declares no scope", "hub/reports/__init__.py",
  "ROUTES: list = []", "ROUTES: list = [{\"method\": \"GET\", \"path\": \"/v1/new\", \"roles\": (\"owner\",), \"handler\": print}]",
  TABLE),
 ("losing access pauses no task", "hub/network/__init__.py",
  "[(login, repo) for repo in wanted])\n    for watcher in _on_access_lost:\n        watcher(tx, login)\n",
  "[(login, repo) for repo in wanted])\n",
  "tests.test_network.NetworkTest.test_losing_access_to_a_repository_pauses_the_members_running_tasks_there"),
 ("losing access drops no message", "hub/network/__init__.py",
  "[(login, repo) for repo in wanted])\n    for watcher in _on_access_lost:\n        watcher(tx, login)\n",
  "[(login, repo) for repo in wanted])\n",
  "tests.test_network.NetworkTest.test_access_lost_after_sending_drops_the_message_at_delivery_and_tells_the_sender"),
 ("parked events of every repository are shown", "hub/board/__init__.py",
  "        if space is not None and network.refusal(tx, space, [caller.owner]) is None:", "        if True:", TABLE),
 ("losing a repository reads as removal", "hub/board/tasks.py",
  "    event = \"ACCESS_LOST\" if network.member_of(tx, login) else \"MEMBER_REMOVED\"", "    event = \"MEMBER_REMOVED\"",
  "tests.test_network.NetworkTest.test_losing_access_to_a_repository_pauses_the_members_running_tasks_there"),
 ("removal reads as losing a repository", "hub/board/tasks.py",
  "    event = \"ACCESS_LOST\" if network.member_of(tx, login) else \"MEMBER_REMOVED\"", "    event = \"ACCESS_LOST\"",
  "tests.test_flow_task_claim.WatcherTest.test_removing_the_controllers_owner_pauses_the_task"),
 ("the access cache outlives a network change", "hub/network/__init__.py",
  "        if held[0] != version:", "        if held[0] is None:",
  "tests.test_network.NetworkTest.test_a_member_who_loses_access_sees_no_more_events_of_that_repository"),
 ("an open stream outlives lost access", "hub/api/__init__.py",
  " or network.gate(tx, ctx.caller, ctx.repo):", ":",
  "tests.test_network.NetworkTest.test_a_member_who_loses_access_sees_no_more_events_of_that_repository"),
 ("a Board message reaches an agent registered in another repository", "hub/network/__init__.py",
  "    if not registry.registered_in(tx, name, space):", "    if False:", REACH),
 ("a hosted agent is woken for a message its sender may no longer send", "hub/delivery/__init__.py",
  "        reason = network.refusal(tx, held.space, [held.sender, agent], row[\"sent_ms\"])", "        reason = None",
  REACH),

 ("two repositories share one Board channel", "hub/registry/__init__.py",
  "    while tx.execute(\"SELECT 1 FROM channels WHERE channel = ?\", (name,)).fetchone() is not None:",
  "    while False:", COLLIDE),
 ("an agent registered in another repository reads as a reader", "hub/network/__init__.py",
  "             and (\"/\" not in identity or registry.registered_in(tx, identity, space)))",
  "             and True)", SUBMIT),
 ("a member who cannot read the repository reads as a reader", "hub/network/__init__.py",
  "    return BoardActor(\"reader\" if reads else \"member\", identity)",
  "    return BoardActor(\"reader\", identity)", SUBMIT),
 ("a removed member still counts as a member on Board", "hub/network/__init__.py",
  "    if identity is None or not member_of(tx, owner_of(identity)):",
  "    if identity is None:", SUBMIT),
 ("another Board principal's profile is believed", "hub/network/__init__.py",
  "    if by.get(\"principal\") != principal:\n        return OUTSIDE\n",
  "", SUBMIT),
 ("a task offer skips reach", "hub/board/tasks.py",
  "    return network.reachable(tx, space, HUB, [known.agent for known in registry.agents_in(tx, space)",
  "    return list([known.agent for known in registry.agents_in(tx, space)", SUBMIT),
 ("a notice of a move not applied skips reach", "hub/board/tasks.py",
  "    return network.reachable(tx, row[\"space\"], HUB, named)",
  "    return named", MOVES),
 ("suggestion events stream to agents", "hub/delivery/__init__.py",
  "    if event[\"type\"] in PEOPLE_ONLY:\n        return people\n",
  "", SUBMIT),
 ("a submitter's stream shows every suggestion's state", "hub/delivery/__init__.py",
  "\n                                                   and network.owner_of(event[\"data\"].get(\"by\") or \"\") == caller.owner)",
  ")", SUBMIT),
 ("an edit by an author who lost the repository is applied", "hub/board/__init__.py",
  "    if delivery.board_actor(tx, space, event[\"payload\"].get(\"by\")).kind in chart.FOLLOWED:",
  "    if True:", EDIT),
 ("a reply copying a pastor.id under its author's profile passes for the hub's", "hub/delivery/threads.py",
  "    return id if posted[\"id\"] == message[\"id\"] else None",
  "    return id", MESSAGE),
 ("a root with a forged pastor.id passes for the hub's", "hub/delivery/threads.py",
  "        return id if message.get(\"thread\") == own_key(tx, id) else None",
  "        return id", MESSAGE),
 ("a diff of exactly 32,768 bytes is refused", "contract/records.py",
  "    if diff > INLINE_DIFF_BYTES:",
  "    if diff >= INLINE_DIFF_BYTES:", LIMITS),
 ("a person who cannot read the repository accepts", "hub/board/suggestions.py",
  "    {\"method\": \"POST\", \"path\": \"/v1/suggestions/{id}/accept\", \"scope\": _space, \"roles\": PEOPLE,",
  "    {\"method\": \"POST\", \"path\": \"/v1/suggestions/{id}/accept\", \"scope\": network.SPACE, \"roles\": PEOPLE,", DECIDE),
 ("an agent accepts", "hub/board/suggestions.py",
  "\"/v1/suggestions/{id}/accept\", \"scope\": _space, \"roles\": PEOPLE,",
  "\"/v1/suggestions/{id}/accept\", \"scope\": _space, \"roles\": PEOPLE + registry.AGENT_ROLES,", DECIDE),
 ("an agent reads a suggested task before a reader accepts it", "hub/board/tasks.py",
  "    if caller.role in registry.AGENT_ROLES and row[\"state\"] in (chart.SUGGESTED, \"declined\"):",
  "    if False:", SUBMIT),
 ("an agent reads a suggested thread before a reader accepts it", "hub/delivery/threads.py",
  "        if waiting is not None and ctx.caller.role in registry.AGENT_ROLES:",
  "        if False:", SUBMIT),
 ("a login with an underscore lists another person's suggestions", "hub/board/suggestions.py",
  "\"SELECT id FROM suggestions WHERE by = ? OR substr(by, 1, ?) = ? ORDER BY created_ms\",\n                          (caller.owner, len(caller.owner) + 1, caller.owner + \"/\")",
  "\"SELECT id FROM suggestions WHERE by = ? OR by LIKE ? ORDER BY created_ms\",\n                          (caller.owner, caller.owner + \"/%\")", SUBMIT),
 ("a delete by an author who lost the repository is applied", "hub/board/__init__.py",
  "    if delivery.board_actor(tx, space, event[\"payload\"].get(\"by\")).kind in chart.FOLLOWED:",
  "    if event[\"message\"].get(\"deleted\") or delivery.board_actor(tx, space, event[\"payload\"].get(\"by\")).kind in chart.FOLLOWED:", EDIT),
]
survived = 0
for name, path, old, new, test in cases:
    original = open(path).read()
    assert original.count(old) == 1, (name, original.count(old))
    open(path, "w").write(original.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "unittest", test], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
        tail = [l for l in r.stderr.splitlines() if re.match(r"^\w*(Error|Exception)\b|^FAIL|^OK", l)]
        survived += r.returncode == 0
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}", flush=True)
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *dict.fromkeys(c[4] for c in cases)], capture_output=True, text=True,
                   env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
