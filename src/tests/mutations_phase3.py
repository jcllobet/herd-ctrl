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
RETRY = "tests.test_flow_work_record.LateWorkTest.test_a_failed_push_is_retried_and_a_record_names_the_last_good_snapshot"
DAEMON = "tests.test_daemon.HubLinkTest."
DAEMON_SESSION = "tests.test_daemon.SessionTest."
GATE = DAEMON_SESSION + "test_only_a_local_program_with_the_daemon_key_gets_an_answer"
RESETS = PRESENCE + "test_a_reset_time_too_big_to_store_is_refused_and_one_too_far_away_is_read_as_unknown"
SNAP = "tests.test_flow_work_record.SnapshotTest."
HOSTILE = SNAP + "test_each_hostile_path_is_included_withheld_or_skipped_before_a_byte_leaves"
cases = [
 ("a second claim of one wake also wins", "hub/delivery/wakes.py",
  "WHERE id = ? AND state IN (?, ?) AND deadline_ms > ?\",\n                     (CLAIMED, now, wake, *OPEN, now)",
  "WHERE id = ? OR state IN (?, ?) OR deadline_ms > ?\",\n                     (CLAIMED, now, wake, *OPEN, now)", WAKE_ONCE),
 ("another agent may ack a wake", "hub/delivery/wakes.py",
  "def ack(tx, caller, wake: str) -> dict:\n    row = _row(tx, wake, caller.agent)",
  "def ack(tx, caller, wake: str) -> dict:\n    row = _row(tx, wake)", WAKE_ONCE),
 ("another agent may read an agent's next wake", "hub/delivery/__init__.py",
  "    if named and named != ctx.caller.agent:", "    if False:", WAKE_ONCE),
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
 ("a number too big for the store reaches it", "contract/schema.py",
  "        if not math.isfinite(value) or abs(value) > SAFE_INTEGER:", "        if False:", RESETS),
 ("a reset months away is kept as known", "contract/platform.py",
  "    if type(ms) is not int or not 0 < ms <= now_ms() + RESET_HORIZON_MS:", "    if type(ms) is not int:", RESETS),
 ("the reset time is not read from the transcript", "local/adapters/claude_code.py",
  "    resets = _rejected((entry.get(\"apiErrorParams\") or {}).get(\"rate_limit_info\") or {})", "    resets = None",
  CONFORMANCE + "test_presence_from_recorded_payloads"),
 ("a hook payload's transcript can block the daemon on a pipe", "contract/platform.py",
  "        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)", "        fd = os.open(path, os.O_RDONLY)",
  CONFORMANCE + "test_presence_from_recorded_payloads"),
 ("an idle wake starts a turn without claiming it", "local/daemon/runtime.py",
  "            if not wake:\n                admitted.append(e)", "            if True:\n                admitted.append(e)",
  CONFORMANCE + "test_wake_delivered_twice_is_claimed_once"),
 ("an expired (null) claim starts a turn", "local/daemon/runtime.py",
  "            if status != 200 or not body:", "            if status != 200:",
  CONFORMANCE + "test_wake_delivered_twice_is_claimed_once"),
 ("a wake that arrives before its message is forgotten", "local/daemon/state.py",
  "            wake = self._ahead.pop(key, None)", "            wake = None",
  CONFORMANCE + "test_wake_delivered_twice_is_claimed_once"),
 ("a wake for a closed session is never delivered", "local/daemon/runtime.py",
  "        if woken and not self.state.alive(woken):\n            self.start_resume(woken)\n", "",
  CONFORMANCE + "test_resume_a_closed_session_the_owner_allowed"),
 ("a running turn gets nothing at its tool boundary", "local/daemon/hooks.py",
  "    entries = d.admit(s, d.state.due(s, NOW))", "    entries = []", CONFORMANCE + "test_inject"),
 ("an agent registers with no harness", "local/daemon/model.py",
  "                \"harness\": self.harness, \"name\":", "                \"harness\": None, \"name\":",
  CONFORMANCE + "test_identify"),
 ("a session id shaped like a flag starts a session", "local/daemon/state.py",
  "SESSION_ID = re.compile(r\"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$\")", "SESSION_ID = re.compile(r\".+\")",
  DAEMON_SESSION + "test_a_hook_without_a_usable_session_id_fails_open_and_starts_no_session"),
 ("a resumed turn runs on the thread that renews leases", "local/daemon/runtime.py",
  "        threading.Thread(target=self.resume, args=(s,), name=\"pastor-resume\", daemon=True).start()",
  "        self.work.submit(self.resume, s)", DAEMON_SESSION + "test_a_resumed_turn_never_holds_up_another_sessions_lease"),
 ("a web page reaches the daemon", "local/daemon/server.py",
  "        if self.headers.get(\"Origin\") is not None or self.headers.get(\"Host\") not in self.server.hosts:",
  "        if self.headers.get(\"Host\") not in self.server.hosts:", GATE),
 ("the daemon answers without its key", "local/daemon/server.py",
  "        if path not in KEYLESS and not hmac.compare_digest(", "        if False and not hmac.compare_digest(", GATE),
 ("one job the hub refuses holds the outbox forever", "local/daemon/hub.py", "JOB_TRIES = 3", "JOB_TRIES = 10 ** 9",
  DAEMON + "test_a_job_the_hub_keeps_refusing_is_parked_and_the_queue_moves_on"),
 ("a usage limit pauses nothing", "local/daemon/runtime.py",
  "        self.work.limited(s, signal.reason, signal.resets_at_ms)\n", "", PAUSE),
 ("a passing API error pauses at once", "local/daemon/work.py", "TROUBLE_MS = 10 * 60 * 1000", "TROUBLE_MS = 0", PAUSE),
 ("a closed session pauses its task as stopped", "local/daemon/work.py",
  "self.submit(self.pause, s, task, \"session_closed\")", "self.submit(self.pause, s, task, \"stopped\")", PAUSE),
 ("a stalled turn is never noticed", "local/daemon/work.py", "now - max(s.tool_ms, held[\"claimed_ms\"]) >= 2 * held",
  "now - max(s.tool_ms, held[\"claimed_ms\"]) >= 200 * held", PAUSE),
 ("the daemon never renews a lease", "local/daemon/work.py", "        if now >= held.get(\"renew_ms\", 0):",
  "        if False:", LEASE),
 ("a session whose process is gone still counts as alive", "local/daemon/state.py",
  "            return any(_running(pid) for pid in list(s.ppids))", "            return True", LEASE),
 ("the daemon never tells the hub its newest snapshot", "local/daemon/work.py",
  "        status, _ = self._call(s, f\"/v1/tasks/{task}/snapshot\", {\"claim\": held[\"claim\"], \"snapshot\": snap})",
  "        status = 200", LEASE),
 ("the hub's lapse record names no snapshot", "hub/board/tasks.py", "            \"snapshot\": snap, \"files\": []",
  "            \"snapshot\": None, \"files\": []", LEASE),
 ("the watcher never wakes an agent whose usage reset", "hub/watcher/__init__.py",
  "            delivery.wake_to_resume(tx, row)", "            pass",
  "tests.test_flow_resume.ResumeTest.test_an_agent_paused_for_usage_is_woken_when_it_resets_and_holds_its_task_again"),
 ("the hub refuses late work", "hub/board/tasks.py", "    if not held or holds(row, caller.agent, claim):",
  "    if True:", LATE),
 ("a push goes out without checking the claim", "local/daemon/work.py",
  "        try:\n            status, body = self._call(s, f\"/v1/tasks/{task}/snapshot\", {\"claim\": held[\"claim\"]})",
  "        try:\n            status, body = 200, {}", LATE),
 ("edits the hooks never saw are never looked for", "local/daemon/work.py",
  "        return now - held[\"scan_ms\"] >= SNAPSHOT_MS or (", "        return (", LATE),
 ("a failed push is never retried", "local/daemon/work.py",
  "        held[\"retry_ms\"] = now_ms() + held[\"backoff_ms\"]", "        held[\"retry_ms\"] = now_ms() + 10 ** 9", RETRY),
 ("a record names only a snapshot pushed for it", "local/daemon/work.py",
  "snap=None if kind == \"late_work\" else held.get(\"snap\")",
  "snap=None if kind == \"late_work\" or saved.tree != (held.get(\"snap\") or {}).get(\"tree\") else held.get(\"snap\")",
  RETRY),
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
  "    env = _env(GIT_INDEX_FILE=os.path.join(scratch, \"index\"))", "    env = _env()", SNAP + "test_a_snapshot_holds_"
  "the_tasks_changes_leaves_the_persons_work_alone_and_reaches_the_origin"),
 ("the person's own changes from before the claim go into the snapshot", "local/daemon/snapshot.py",
  "        if path in baseline and baseline[path] == now:\n            continue\n", "",
  SNAP + "test_a_snapshot_holds_the_tasks_changes_leaves_the_persons_work_alone_and_reaches_the_origin"),
 ("a symlink is followed", "local/daemon/snapshot.py", "        seen = os.lstat(full)", "        seen = os.stat(full)", HOSTILE),
 ("a path beyond a symlinked folder is read", "local/daemon/snapshot.py",
  "                return Verdict(clean, SKIP, \"beyond_link\")", "                pass", HOSTILE),
 ("binary or NUL-bearing content is scanned as text", "local/daemon/snapshot.py",
  "        text = data.decode(\"utf-8\") if b\"\\0\" not in data else None", "        text = data.decode(\"utf-8\", \"replace\")",
  HOSTILE),
 ("the secret scan reads only the start of a file", "local/daemon/snapshot.py", "    if holds_secret(text):",
  "    if holds_secret(text[:10]):", HOSTILE),
 ("a high-entropy token assignment is no longer a secret", "local/daemon/snapshot.py", "ENTROPY_BITS = 4.0",
  "ENTROPY_BITS = 9.0", HOSTILE),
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
