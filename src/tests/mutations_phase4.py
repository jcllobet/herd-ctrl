import os
import re
import subprocess
import sys

PY = sys.executable
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ASK = "tests.test_flow_ask."
CHART = ASK + "AskChartTest.test_the_chart_in_code_makes_the_checked_models_moves"
ACCESS = ASK + "AskHubTest.test_a_question_is_about_the_repository_of_the_agent_that_answers"
WALK = ASK + "AskHubTest.test_a_question_walks_to_one_answer_in_the_thread_and_the_askers_inbox"
EXPIRY = ASK + "AskHubTest.test_a_question_that_ends_unanswered_expires_and_tells_the_asking_side_once"
APART = ASK + "AskHubTest.test_nothing_about_a_question_reaches_the_asked_working_agent"
SCAN = ASK + "AnswerScanTest.test_an_answer_shaped_like_a_secret_is_caught"
DAEMON = ASK + "AskDaemonTest.test_a_question_the_daemon_cannot_answer_expires_with_the_reason_the_asker_sees"
CONFINED = ASK + "AskDaemonTest.test_the_fork_runs_confined_whatever_the_question"
FORK = "tests.test_adapter_conformance.AdapterConformance.test_fork_ask_answers_once_and_never_writes_to_the_asked_session"
ADAPTER, ASKS, ASKED = "local/adapters/claude_code.py", "hub/delivery/asks.py", "local/daemon/asked.py"
cases = [
 ("the fork resumes the working session itself", ADAPTER,
  "\"--resume\", session_id, \"--fork-session\", ", "\"--resume\", session_id, ", FORK),
 ("the daemon answers an ask wake in the working session", "local/daemon/runtime.py",
  "        if wake.get(\"reason\") == \"ask\":\n            self.asked.take(s, wake)\n            return\n", "", FORK),
 ("the daemon forks without winning the claim", ASKED,
  "        if status != 200 or not claimed:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"",
  "        if False:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"", FORK),
 ("the hub checks the named repository, not the one the fork reads", ASKS,
  "    space = registry.agent_space(tx, asked)\n",
  "    space = registry.normalize_space(body[\"repo\"]) if body.get(\"repo\") else network.SPACE\n", ACCESS),
 ("an agent named with another repository is asked anyway", ASKS, "        if repo not in (None, space):",
  "        if False:", ACCESS),
 ("a question naming a repository falls through to the person's agent elsewhere", ASKS,
  "AND space = coalesce(?, space) \"", "AND coalesce(?, 1) \"", ACCESS),
 ("only the asker's owner must read the repository", ASKS,
  "    reason = network.refusal(tx, space, [asker, asked])", "    reason = network.refusal(tx, space, [asker])", ACCESS),
 ("a hosted agent is asked as if it had a session", ASKS,
  "    if reason is None and kind != \"local_harness\":", "    if False:", ACCESS),
 ("an agent asks itself", ASKS, "    if asked == caller.agent:", "    if False:", ACCESS),
 ("any agent reads any question", ASKS,
  "    if row is None or caller.agent not in [row[role] for role in roles]:", "    if row is None:", WALK),
 ("the chart lets a fork that fails hang", "hub/delivery/ask_chart.py",
  "    \"answering\": {\"EXPIRE\": \"expired\", \"POST_ANSWER\": \"answered\"},",
  "    \"answering\": {\"POST_ANSWER\": \"answered\"},", CHART),
 ("the claim starts no answer", ASKS,
  "    if wake[\"state\"] == wakes.CLAIMED:\n        _move(tx, row, \"START_ANSWER\", wake[\"agent\"])\n", "", WALK),
 ("the answer reaches the thread but not the asker's inbox", "hub/delivery/__init__.py",
  "f\"(m.space = ? OR {OWN_ASKS})\"], [agent, owner, caller.space, agent]",
  "\"(m.space = ? OR ? IS NULL)\"], [agent, owner, caller.space, agent]", WALK),
 ("the answer is posted as the working agent", ASKS, "sender=_fork_of(tx, row[\"asked\"]),",
  "sender=row[\"asked\"],", APART),
 ("the answer also reaches the asked agent's inbox", ASKS, "    delivery.post(tx, message, [row[\"asker\"]])",
  "    delivery.post(tx, message, [row[\"asker\"], row[\"asked\"]])", APART),
 ("an answer is posted after the asker lost access", ASKS,
  "    if reason:\n        return _expire(tx, row, f\"not answered: {reason}\", caller.agent)",
  "    if False:\n        return _expire(tx, row, f\"not answered: {reason}\", caller.agent)", APART),
 ("a question is shown after the asker lost access", ASKS,
  "    if reason:\n        raise PastorError(\"forbidden\", f\"question {ask} is closed to you",
  "    if False:\n        raise PastorError(\"forbidden\", f\"question {ask} is closed to you", APART),
 ("the expiry notice ignores access", ASKS,
  "    told = network.refusal(tx, row[\"space\"], [row[\"asker\"]]) is None", "    told = True", APART),
 ("an expired question is not told to the asker's owner", ASKS, "    if told:\n        delivery.notice(",
  "    if False:\n        delivery.notice(", EXPIRY),
 ("the watcher never expires a question", "hub/watcher/__init__.py", "        asks.expire_due(tx, now)\n", "", EXPIRY),
 ("a question to an agent out of usage waits for the deadline", ASKS,
  "    if registry.shown_of(tx, asked) == registry.LIMITED:", "    if False:", EXPIRY),
 ("the question is passed as an argument", ADAPTER, "*fork_argv(identity.session_id, never)]",
  "*fork_argv(identity.session_id, never), prompt[-60:]]", CONFINED),
 ("a question can close its own frame", "local/adapters/__init__.py",
  "{question.replace('PASTOR_QUESTION', 'PASTOR-QUESTION')}", "{question}", CONFINED),
 ("the fork may write and run commands", ADAPTER, "FORK_TOOLS = \"Read,Grep,Glob\"",
  "FORK_TOOLS = \"Read,Grep,Glob,Write,Bash\"", CONFINED),
 ("the fork may ask for or skip permissions", ADAPTER, "\"--permission-mode\", \"dontAsk\", ", "", CONFINED),
 ("no deny rules", ADAPTER, "\"--disallowedTools\", *[f\"Read(**/{name})\" for name in never.names],",
  "\"--disallowedTools\",", CONFINED),
 ("the deny rules miss .netrc", "local/daemon/model.py", "\"credentials*\", \".netrc\", ", "\"credentials*\", ", CONFINED),
 ("the deny rules miss the daemon's home", ADAPTER, "*[f\"Read(/{folder}/**)\" for folder in never.folders],", "",
  CONFINED),
 ("the fork keeps a transcript", ADAPTER, "\"--no-session-persistence\",", "", CONFINED),
 ("the fork loads MCP servers", ADAPTER, "\"--strict-mcp-config\", ", "", CONFINED),
 ("the fork loads project settings", ADAPTER, "\"--setting-sources\", \"\",", "\"--setting-sources\", \"project\",",
  CONFINED),
 ("the fork runs hooks", ADAPTER, "{\"disableAllHooks\": True}", "{}", CONFINED),
 ("the fork has no turn limit", ADAPTER, "\"--max-turns\", str(FORK_TURNS), ", "", CONFINED),
 ("the fork inherits the daemon's environment", ADAPTER, "env=fork_env(), ", "", CONFINED),
 ("answers stay on for a project the owner turned off", ASKED, "        if self.d.listed(ANSWERS_OFF, s.cwd):",
  "        if False:", DAEMON),
 ("\"*\" in answers-off.json is ignored", "local/daemon/runtime.py", "p == \"*\" or ", "", DAEMON),
 ("a secret-shaped answer is posted", ASKED, "        if holds_secret(text):", "        if False:", DAEMON),
 ("the fork has no time limit", ADAPTER, "signal.alarm(int(sys.argv[1])); ", "", DAEMON),
 ("a daemon error leaves the question answering", ASKED, "        except Exception as exc:\n            log_event(\"ask.broke\"",
  "        except ZeroDivisionError as exc:\n            log_event(\"ask.broke\"", DAEMON),
 ("the scan misses GitLab tokens", "local/daemon/model.py",
  "    (re.compile(r\"\\bglpat-[A-Za-z0-9_\\-]{20,}\"), \"[redacted]\"),\n", "", SCAN),
 ("the scan misses a private key without its end", "local/daemon/model.py",
  "(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)", ".*?-----END [A-Z ]*PRIVATE KEY-----", SCAN),
 ("install never turns answers off", "local/install/__init__.py",
  "    if args.no_answers:\n", "    if False:\n",
  "tests.test_installers.ClaudeInstallTest.test_hooks_mcp_server_and_section_point_at_the_daemon_port"),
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
