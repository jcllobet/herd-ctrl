import os
import re
import subprocess
import sys
import tempfile

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TABLE = "tests.test_network.NetworkTest.test_no_route_serves_a_repository_to_a_member_who_lost_it"
REACH = "tests.test_follower.FollowerTest.test_a_board_message_reaches_only_agents_registered_in_its_repository"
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
  "r.recipient IN (?, ?) AND m.space = ? \"", "r.recipient IN (?, ?) AND ? IS NOT NULL \"", OWN),
 ("the inbox reads every repository", "hub/delivery/__init__.py",
  "    where, args = [\"r.recipient IN (?, ?)\", \"m.space = ?\"]",
  "    where, args = [\"r.recipient IN (?, ?)\", \"? IS NOT NULL\"]", OWN),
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
  "    if holder is not None:", "    if False:",
  "tests.test_follower.FollowerTest.test_a_repository_whose_board_channel_another_holds_cannot_join"),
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
