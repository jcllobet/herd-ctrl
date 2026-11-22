import os
import re
import subprocess
import sys
import tempfile

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WAKE = "tests.test_flow_wake.WakeTest."
WAKE_ONCE = WAKE + "test_a_wake_delivered_twice_is_claimed_once"
WATCHER = WAKE + "test_the_watcher_redelivers_an_unclaimed_wake_then_expires_it_telling_the_owner_once"
PRESENCE = "tests.test_presence.WaitingReasonTest."
CONFORMANCE = "tests.test_adapter_conformance.AdapterConformance."
PAUSE = "tests.test_flow_pause.PauseTest.test_each_way_a_held_task_stops_pauses_it_with_its_reason_and_saved_work"
LEASE = ("tests.test_flow_pause.LeaseTest."
         "test_the_daemon_renews_the_lease_while_the_session_lives_and_it_lapses_once_the_session_is_gone")
LATE = ("tests.test_flow_work_record.LateWorkTest."
        "test_edits_after_the_task_moved_on_are_posted_as_late_work_and_never_pushed")
DAEMON = "tests.test_daemon.HubLinkTest."
SNAP = "tests.test_flow_work_record.SnapshotTest."
cases = [
 ("a second claim of one wake also wins", "hub/delivery/wakes.py",
  "WHERE id = ? AND state IN (?, ?) AND deadline_ms > ?\",\n                     (CLAIMED, now, wake, *OPEN, now)",
  "WHERE id = ? OR state IN (?, ?) OR deadline_ms > ?\",\n                     (CLAIMED, now, wake, *OPEN, now)", WAKE_ONCE),
 ("a claim after the deadline is not refused", "hub/delivery/wakes.py",
  "    if row[\"state\"] == EXPIRED or (row[\"state\"] in OPEN and now >= row[\"deadline_ms\"]):",
  "    if row[\"state\"] == EXPIRED:", WATCHER),
 ("the watcher never redelivers a handed wake", "hub/delivery/__init__.py", "    wakes.requeue_due(tx, now)\n", "",
  WATCHER),
 ("an expired wake tells its owner on every tick", "hub/delivery/wakes.py",
  "(EXPIRED, row[\"id\"], *OPEN))", "(QUEUED, row[\"id\"], *OPEN))", WATCHER),
 ("usage never shows in presence", "hub/registry/__init__.py",
  "    return LIMITED if usage == LIMITED and presence_state != OFFLINE else VIEW[presence_state]",
  "    return VIEW[presence_state]", PRESENCE + "test_an_agent_out_of_usage_shows_limited_and_its_mail_waits_with_reason_limited"),
 ("text of an unread message is forgotten after 7 days", "hub/delivery/__init__.py",
  "\"r.state IN (?, ?, ?)))) LIMIT ?\"", "\"r.state IN (?, ?, ?) AND 0))) LIMIT ?\"",
  PRESENCE + "test_the_hub_keeps_message_text_only_as_a_delivery_cache"),
 ("the reset time is not read from the transcript", "local/adapters/claude_code.py",
  "    resets = _rejected((entry.get(\"apiErrorParams\") or {}).get(\"rate_limit_info\") or {})", "    resets = None",
  CONFORMANCE + "test_presence_from_recorded_payloads"),
 ("an idle wake starts a turn without claiming it", "local/daemon/runtime.py",
  "            if not wake:\n                admitted.append(e)", "            if True:\n                admitted.append(e)",
  CONFORMANCE + "test_wake_delivered_twice_is_claimed_once"),
 ("a wake for a closed session is never delivered", "local/daemon/runtime.py",
  "        if not self.state.alive(s):\n            self.work.submit(self.resume, s)\n", "",
  CONFORMANCE + "test_resume_a_closed_session_the_owner_allowed"),
 ("a running turn gets nothing at its tool boundary", "local/daemon/hooks.py",
  "    entries = d.admit(s, d.state.due(s, NOW))", "    entries = []", CONFORMANCE + "test_inject"),
 ("an agent registers with no harness", "local/daemon/model.py",
  "                \"harness\": self.harness, \"name\":", "                \"harness\": None, \"name\":",
  CONFORMANCE + "test_identify"),
 ("a usage limit pauses nothing", "local/daemon/runtime.py",
  "        self.work.limited(s, signal.reason, signal.resets_at_ms)\n", "", PAUSE),
 ("a closed session pauses its task as stopped", "local/daemon/work.py",
  "self.submit(self.pause, s, task, \"session_closed\")", "self.submit(self.pause, s, task, \"stopped\")", PAUSE),
 ("a stalled turn is never noticed", "local/daemon/work.py", "now - max(s.tool_ms, held[\"claimed_ms\"]) >= 2 * held",
  "now - max(s.tool_ms, held[\"claimed_ms\"]) >= 200 * held", PAUSE),
 ("the daemon never renews a lease", "local/daemon/work.py", "if alive and now >= held.get(\"renew_ms\", 0):",
  "if False:", LEASE),
 ("a session whose process is gone still counts as alive", "local/daemon/state.py",
  "            return any(_running(pid) for pid in list(s.ppids))", "            return True", LEASE),
 ("the watcher never wakes an agent whose usage reset", "hub/watcher/__init__.py",
  "            delivery.wake_to_resume(tx, row)", "            pass",
  "tests.test_flow_resume.ResumeTest.test_an_agent_paused_for_usage_is_woken_when_it_resets_and_holds_its_task_again"),
 ("the hub refuses late work", "hub/board/tasks.py", "    if not held or holds(row, caller.agent, claim):",
  "    if True:", LATE),
 ("late work is pushed", "local/daemon/work.py", "push=kind != \"late_work\")", "push=True)", LATE),
 ("queued reports replay without a heartbeat after an outage", "local/daemon/hub.py",
  "            if self._revived is not None and s.key not in self._revived:", "            if False:",
  DAEMON + "test_after_the_hub_was_out_a_sessions_heartbeat_reaches_it_before_the_queued_delivery_report"),
 ("a restarted daemon forgets its sessions", "local/daemon/state.py",
  ",\n                     \"sessions\": [s.saved() for s in self.sessions.values() if s.harness]}", "}",
  DAEMON + "test_a_restarted_daemon_keeps_heartbeating_its_open_idle_session_past_30_minutes"),
 ("install writes no StopFailure hooks", "local/install/__init__.py",
  "            Hook(\"StopFailure\", session), Hook(\"StopFailure\", rewake),\n", "",
  "tests.test_installers.ClaudeInstallTest.test_hooks_mcp_server_and_section_point_at_the_daemon_port"),
 ("the snapshot stages into the person's own index", "local/daemon/snapshot.py",
  "env = {**os.environ, \"GIT_INDEX_FILE\": os.path.join(scratch, \"index\")}", "env = {**os.environ}",
  SNAP + "test_a_snapshot_leaves_the_persons_work_alone_and_reaches_the_origin"),
 ("a high-entropy token assignment is no longer a secret", "local/daemon/snapshot.py", "ENTROPY_BITS = 4.0",
  "ENTROPY_BITS = 9.0", SNAP + "test_secrets_are_withheld_whole_from_the_tree_the_diff_and_the_record"),
 ("a refused refs/pastor push does not fall back to a branch", "local/daemon/snapshot.py",
  "for target in (REF + task, \"refs/heads/\" + BRANCH + task):", "for target in (REF + task,):",
  SNAP + "test_a_push_the_origin_refuses_under_refs_pastor_lands_on_a_branch"),
]
survived = 0
for name, path, old, new, test in cases:
    original = open(path).read()
    assert original.count(old) == 1, (name, original.count(old))
    open(path, "w").write(original.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "unittest", test], capture_output=True, text=True, timeout=300,
                           env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
        tail = [l for l in r.stderr.splitlines() if re.match(r"^\w*(Error|Exception)\b|^FAIL|^OK", l)]
        survived += r.returncode == 0
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}", flush=True)
    except subprocess.TimeoutExpired:
        print(f"CAUGHT {name}: {test}: the test did not finish in 300 s", flush=True)
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *dict.fromkeys(c[4] for c in cases)], capture_output=True, text=True,
                   env={**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp()})
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
