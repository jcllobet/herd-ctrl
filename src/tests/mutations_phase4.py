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
CONFINED = ASK + "AskDaemonTest.test_the_fork_reads_only_its_registered_repository_whatever_the_question_or_folder"
RETRY = ASK + "AskDaemonTest.test_a_retried_ask_posts_one_question_and_a_new_id_or_an_ended_one_asks_again"
FORK = "tests.test_adapter_conformance.AdapterConformance.test_fork_ask_answers_once_and_never_writes_to_the_asked_session"
ADAPTER, ASKS, ASKED = "local/adapters/claude_code.py", "hub/delivery/asks.py", "local/daemon/asked.py"
ARGV = ("    return [binary(), \"-p\", \"--resume\", session_id, \"--fork-session\", \"--no-session-persistence\",\n"
        "            \"--tools\", FORK_TOOLS, \"--permission-mode\", \"dontAsk\", \"--strict-mcp-config\", \"--setting-sources\", \"\",\n"
        "            \"--settings\", fork_settings(boundary), \"--max-turns\", str(FORK_TURNS), \"--output-format\", \"json\",")
FLAGS = ("-p", "--resume", "--fork-session", "--no-session-persistence", "--tools", "--permission-mode",
         "--strict-mcp-config", "--setting-sources", "--settings", "--max-turns", "--output-format")
NAMES = (".env*", "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials*", ".netrc", ".npmrc",
         ".pypirc")
cases = [
 *[(f"the fork command drops {flag}", ADAPTER, ARGV, ARGV.replace(f"\"{flag}\",", "", 1), CONFINED) for flag in FLAGS],
 ("the fork command puts --settings after its value", ADAPTER, "\"--settings\", fork_settings(boundary),",
  "fork_settings(boundary), \"--settings\",", CONFINED),
 ("the boundary's rules are allow rules", ADAPTER, "\"permissions\": {\"deny\": deny}", "\"permissions\": {\"allow\": deny}",
  CONFINED),
 ("no rule for a never-share name", ADAPTER, "    deny = [f\"Read(**/{name})\" for name in boundary.names]\n",
  "    deny = []\n", CONFINED),
 *[(f"the never-share list misses {name}", "local/daemon/model.py", f"\"{name}\",", "", CONFINED) for name in NAMES[:-1]],
 ("the never-share list misses .pypirc", "local/daemon/model.py", ", \".pypirc\")", ")", CONFINED),
 ("no rule for what is under a folder", ADAPTER, "deny += [f\"Read(/{pattern})\", f\"Read(/{pattern}/**)\"]",
  "deny += [f\"Read(/{pattern})\"]", CONFINED),
 ("no rule for the path itself", ADAPTER, "deny += [f\"Read(/{pattern})\", f\"Read(/{pattern}/**)\"]",
  "deny += [f\"Read(/{pattern}/**)\"]", CONFINED),
 ("Claude Code's own folder is readable", ADAPTER, "    for path in (*boundary.paths, _config_dir()):",
  "    for path in boundary.paths:", CONFINED),
 ("a work tree changed during the fork is not noticed", ASKED,
  "            if not set(self._boundary(s).paths) <= set(fence.paths):", "            if False:", DAEMON),
 ("paths go into rules unescaped", ADAPTER, "        pattern = UNSAFE.sub(\"*\", path)\n", "        pattern = path\n", CONFINED),
 ("nested repositories are readable", ASKED, "    return os.path.lexists(os.path.join(folder, \".git\")) or (",
  "    return False and (", CONFINED),
 ("a nested bare repository is readable", ASKED,
  "        os.path.isfile(os.path.join(folder, \"HEAD\")) and os.path.isdir(os.path.join(folder, \"objects\")))",
  "        False)", CONFINED),
 ("ignored paths are readable", ASKED, "{os.path.join(root, path.rstrip(\"/\")) for path in ignored}", "set()",
  CONFINED),
 ("links and hard links are readable", ASKED, "            if not stat.S_ISREG(seen.st_mode) or seen.st_nlink > 1:",
  "            if False:", CONFINED),
 ("the fork runs in the session's current folder", ASKED, "        return boundary(s.root, os.path.realpath(self.d.home))",
  "        return boundary(s.cwd, os.path.realpath(self.d.home))", CONFINED),
 ("a later hook moves the registered root", "local/daemon/state.py", "            if identity.cwd:\n                s.cwd = identity.cwd\n",
  "            if identity.cwd:\n                s.cwd = identity.cwd\n                s.root = identity.cwd\n", CONFINED),
 ("a gone work tree is not noticed", ASKED, "        if top is None or os.path.realpath(top) != s.root:", "        if False:",
  DAEMON),
 ("the fork's children live on", ADAPTER, "stderr=subprocess.DEVNULL, text=True, start_new_session=True)",
  "stderr=subprocess.DEVNULL, text=True)", DAEMON),
 ("the daemon waits for the fork without end", ADAPTER, "proc.communicate(prompt, timeout=limit + FORK_GRACE_S)",
  "proc.communicate(prompt)", DAEMON),
 ("the fork has no time limit", ADAPTER, "signal.alarm(int(sys.argv[1])); ", "", DAEMON),
 ("the fork resumes the working session itself", ADAPTER,
  "\"--resume\", session_id, \"--fork-session\", ", "\"--resume\", session_id, ", FORK),
 ("the daemon answers an ask wake in the working session", "local/daemon/runtime.py",
  "        if wake.get(\"reason\") == \"ask\":\n            self.asked.take(s, wake)\n            return\n", "", FORK),
 ("the daemon forks without winning the claim", ASKED,
  "        if status != 200 or not claimed:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"",
  "        if False:\n            log_event(\"ask.dropped\", agent=s.agent, ask=ask, step=\"claim\"", FORK),
 ("an agent the asker cannot read is picked", ASKS, "        if network.refusal(tx, row[\"space\"], [asker]) is None:",
  "        if True:", ACCESS),
 ("a revoked agent is asked", ASKS, "\"AND revoked_ms IS NULL AND space", "\"AND space", ACCESS),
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
 ("a question stays open after an owner lost access", ASKS, "network.on_access_lost(_access_lost)\n", "", EXPIRY),
 ("a question stays open after the asker lost access", ASKS, "network.on_access_lost(_access_lost)\n", "", APART),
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
 ("a retried ask posts a second question", ASKS, "body.get(\"id\") or json.dumps([", "str(now_ms()) or json.dumps([", RETRY),
 ("an ended question is returned again", ASKS, "not body.get(\"id\") and earlier[\"state\"] in chart.FINAL", "False", RETRY),
 ("the question is passed as an argument", ADAPTER, "*fork_argv(identity.session_id, boundary)]",
  "*fork_argv(identity.session_id, boundary), prompt[-60:]]", CONFINED),
 ("a question can close its own frame", "local/adapters/__init__.py",
  "{question.replace('PASTOR_QUESTION', 'PASTOR-QUESTION')}", "{question}", CONFINED),
 ("the fork may write and run commands", ADAPTER, "FORK_TOOLS = \"Read,Grep,Glob\"",
  "FORK_TOOLS = \"Read,Grep,Glob,Write,Bash\"", CONFINED),
 ("the fork may ask for or skip permissions", ADAPTER, "\"--permission-mode\", \"dontAsk\", ", "", CONFINED),
 ("the fork loads project settings", ADAPTER, "\"--setting-sources\", \"\",", "\"--setting-sources\", \"project\",",
  CONFINED),
 ("the fork runs hooks", ADAPTER, "{\"disableAllHooks\": True, ", "{", CONFINED),
 ("the fork inherits the daemon's environment", ADAPTER, "env=fork_env(), ", "", CONFINED),
 ("answers stay on for a project the owner turned off", ASKED, "        if self.d.listed(ANSWERS_OFF, s.root or \"\"):",
  "        if False:", DAEMON),
 ("\"*\" in answers-off.json is ignored", "local/daemon/runtime.py", "p == \"*\" or ", "", DAEMON),
 ("a secret-shaped answer is posted", ASKED, "        if holds_secret(text):", "        if False:", DAEMON),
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
