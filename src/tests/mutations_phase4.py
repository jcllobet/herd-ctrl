import os
import re
import subprocess
import sys

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ASK = "tests.test_flow_ask."
CHART = ASK + "AskChartTest.test_the_chart_in_code_makes_the_checked_models_moves"
ACCESS = ASK + "AskHubTest.test_who_may_ask_whom_about_which_repository"
WALK = ASK + "AskHubTest.test_a_question_walks_to_one_answer_in_the_thread_and_the_askers_inbox"
EXPIRY = ASK + "AskHubTest.test_a_question_that_ends_unanswered_expires_and_tells_both_owners_once"
STREAM = ASK + "AskHubTest.test_ask_events_stream_only_to_who_may_read_the_question"
TOOLS = ASK + "ForkQuestionTest.test_the_question_text_cannot_change_the_forks_tools_or_flags"
DAEMON = ASK + "AskDaemonTest.test_a_question_the_daemon_cannot_answer_expires_with_the_reason_the_asker_sees"
FORK = "tests.test_adapter_conformance.AdapterConformance.test_fork_ask_answers_once_and_never_writes_to_the_asked_session"
cases = [
 ("the fork resumes the working session itself", "local/adapters/claude_code.py",
  "\"--resume\", session_id, \"--fork-session\", ", "\"--resume\", session_id, ", FORK),
 ("the daemon answers an ask wake in the working session", "local/daemon/runtime.py",
  "        if wake.get(\"reason\") == \"ask\":\n            self.asked.take(s, wake)\n            return\n", "", FORK),
 ("the daemon forks without winning the claim", "local/daemon/asked.py",
  "        if status != 200 or not claimed:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"",
  "        if False:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"", FORK),
 ("only the asker's owner must read the repository", "hub/delivery/asks.py",
  "    reason = network.refusal(tx, space, [asker, asked])", "    reason = network.refusal(tx, space, [asker])", ACCESS),
 ("a hosted agent is asked as if it had a session", "hub/delivery/asks.py",
  "    if reason is None and kind != \"local_harness\":", "    if False:", ACCESS),
 ("a person's question goes to their latest agent anywhere", "hub/delivery/asks.py",
  "\"ORDER BY space IS ? DESC, coalesce(seen_ms, 0) DESC, id LIMIT 1\", (to, repo)",
  "\"ORDER BY coalesce(seen_ms, 0) DESC, id LIMIT 1\", (to,)", ACCESS),
 ("the chart lets a fork that fails hang", "hub/delivery/ask_chart.py",
  "    \"answering\": {\"EXPIRE\": \"expired\", \"POST_ANSWER\": \"answered\"},",
  "    \"answering\": {\"POST_ANSWER\": \"answered\"},", CHART),
 ("the claim starts no answer", "hub/delivery/asks.py",
  "    if wake[\"state\"] == wakes.CLAIMED:\n        _move(tx, row, \"START_ANSWER\", wake[\"agent\"])\n", "", WALK),
 ("the answer reaches the thread but not the asker's inbox", "hub/delivery/__init__.py",
  "f\"(m.space = ? OR {OWN_ASKS})\"], [agent, owner, caller.space, agent]",
  "\"(m.space = ? OR ? IS NULL)\"], [agent, owner, caller.space, agent]", WALK),
 ("the watcher never expires a question", "hub/watcher/__init__.py", "        asks.expire_due(tx, now)\n", "", EXPIRY),
 ("an expired question tells only the asker", "hub/delivery/asks.py",
  "    for names, urgency in (([row[\"asker\"]], \"normal\"), (owners, \"low\")):",
  "    for names, urgency in (([row[\"asker\"]], \"normal\"),):", EXPIRY),
 ("a question to an agent out of usage waits for the deadline", "hub/delivery/asks.py",
  "    if registry.shown_of(tx, asked) == registry.LIMITED:", "    if False:", EXPIRY),
 ("network questions never reach the stream", "hub/delivery/__init__.py",
  "\"wake.claimed\", \"wake.expired\", \"ask.updated\"})", "\"wake.claimed\", \"wake.expired\"})", STREAM),
 ("the question is passed as an argument", "local/adapters/claude_code.py",
  "    proc = subprocess.Popen(fork_argv(identity.session_id), cwd=identity.cwd,",
  "    proc = subprocess.Popen(fork_argv(identity.session_id) + [prompt[-60:]], cwd=identity.cwd,", TOOLS),
 ("a question can close its own frame", "local/adapters/__init__.py",
  "{question.replace('PASTOR_QUESTION', 'PASTOR-QUESTION')}", "{question}", TOOLS),
 ("answers stay on for a project the owner turned off", "local/daemon/asked.py",
  "        if self.d.listed(ANSWERS_OFF, s.cwd):", "        if False:", DAEMON),
 ("a secret-shaped answer is posted", "local/daemon/asked.py", "        if holds_secret(text):", "        if False:",
  DAEMON),
 ("install never turns answers off", "local/install/__init__.py",
  "    if args.no_answers:\n", "    if False:\n",
  "tests.test_installers.ClaudeInstallTest.test_hooks_mcp_server_and_section_point_at_the_daemon_port"),
 ("the fork has no time limit", "local/adapters/claude_code.py",
  "        out, _ = proc.communicate(prompt, timeout=timeout_s)", "        out, _ = proc.communicate(prompt)", DAEMON),
]
env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
survived = 0
for name, path, old, new, test in cases:
    original = open(path).read()
    assert original.count(old) == 1, (name, original.count(old))
    open(path, "w").write(original.replace(old, new))
    try:
        r = subprocess.run([PY, "-m", "unittest", test], capture_output=True, text=True, timeout=300, env=env)
        tail = [l for l in r.stderr.splitlines() if re.match(r"^\w*(Error|Exception)\b|^FAIL|^OK", l)]
        survived += r.returncode == 0
        print(f"{'CAUGHT' if r.returncode else 'SURVIVED'} {name}: {test}: {' | '.join(tail[:2])[:240]}", flush=True)
    except subprocess.TimeoutExpired:
        print(f"CAUGHT {name}: {test}: the test did not finish in 300 s", flush=True)
    finally:
        open(path, "w").write(original)
r = subprocess.run([PY, "-m", "unittest", *dict.fromkeys(c[4] for c in cases)], capture_output=True, text=True, env=env)
print("restored:", r.stderr.strip().splitlines()[-1])
sys.exit(1 if survived or r.returncode else 0)
