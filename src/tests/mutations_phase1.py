import os
import re
import subprocess
import sys
import tempfile

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TABLE = "tests.test_network.NetworkTest.test_no_route_serves_a_repository_to_a_member_who_lost_it_or_to_an_agent_registered_elsewhere"
cases = [
 ("the central check is gone", "hub/network/__init__.py",
  "    if reason:\n        raise PastorError(\"forbidden\", f\"{ctx.caller.agent} is refused",
  "    if False:\n        raise PastorError(\"forbidden\", f\"{ctx.caller.agent} is refused", TABLE),
 ("the repository a request names is not checked", "hub/network/__init__.py",
  "            reason = refused(tx, ctx.caller, repo)\n", "", TABLE),
 ("an agent token is not bound to its repository", "hub/network/__init__.py",
  "(SPACE, caller.space or repo)", "(SPACE, repo)", TABLE),
 ("an agent token leaves its repository", "hub/network/__init__.py",
  "    if caller.space not in (None, repo) and repo != SPACE:", "    if False:", TABLE),
 ("pastor_task skips the gate", "hub/mcp/__init__.py",
  "    return route.handler(ctx._replace(repo=network.admit(ctx, route.scope, body)), body)",
  "    return route.handler(ctx._replace(repo=ctx.caller.space), body)", TABLE),
 ("a thread is placed in the caller's repository", "hub/delivery/threads.py",
  "        raise _no_thread(body[\"thread\"])\n    return row[\"space\"]",
  "        raise _no_thread(body[\"thread\"])\n    return ctx.caller.space or \"network\"", TABLE),
 ("a decision is placed in the caller's repository", "hub/decisions/__init__.py",
  "    return _get(tx, body[\"decision\"]).space", "    return ctx.caller.space or \"network\"", TABLE),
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
  "        if space is not None and network.refusal(tx, [caller.owner], space) is None:", "        if True:", TABLE),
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
  " or network.refused(tx, ctx.caller, ctx.repo):", ":",
  "tests.test_network.NetworkTest.test_a_member_who_loses_access_sees_no_more_events_of_that_repository"),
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
