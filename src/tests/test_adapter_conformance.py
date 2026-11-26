import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from local import adapters
from contract.platform import log_event
from local.daemon.model import agent_id
from tests.fake_hub import FakeHub, LocalDaemon

ADAPTER = os.environ.get("PASTOR_ADAPTER", "claude-code")
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
FAKE_CLAUDE = """import json, os, subprocess, sys
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude.log")
with open(LOG, "a") as out:
    out.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": sys.stdin.read()}) + "\\n")
if "--fork-session" not in sys.argv:
    subprocess.Popen(["sleep", "60"])
print(json.dumps({"type": "result", "result": "ok"}))
"""


class ClaudeCodeDriver:
    def __init__(self, daemon: LocalDaemon, folder: str):
        self.daemon, self.folder = daemon, folder
        with open(os.path.join(FIXTURES, "claude_code.json")) as file:
            self.fixtures = json.load(file)
        self.project = os.path.join(folder, "project")
        subprocess.run(["git", "init", "-q", self.project], check=True)
        self.session_id = self.fixtures["payloads"]["session_start"]["session_id"]
        self.agent = agent_id("jan", "claude-code", self.session_id)
        self.log = os.path.join(folder, "claude.log")
        script = os.path.join(folder, "claude")
        with open(script, "w") as out:
            out.write(f"#!{sys.executable}\n{FAKE_CLAUDE}")
        os.chmod(script, 0o755)
        self.env = {"PASTOR_CLAUDE_BIN": script}
        pipe = os.path.join(folder, "pipe.jsonl")
        os.mkfifo(pipe)
        usage = ("limited", None, "stop_failure")
        bad = [("stop_failure_usage_limit", {"transcript_path": self.resets_at(i, value)}, "usage", usage)
               for i, value in enumerate((1e308, float("inf"), float("nan"), -1, True, 10 ** 30, 10 ** 400))]
        self.presence = [("session_start", {}, "signal", "session_start"),
                         ("user_prompt_submit", {}, "signal", "prompt"),
                         ("stop_failure_usage_limit", {}, "usage", ("limited", 1795356818000, "stop_failure")),
                         ("stop_failure_rate_limit", {}, "usage", usage),
                         ("stop_failure_rate_limit", {"transcript_path": pipe}, "usage", usage),
                         ("stop_failure_billing_error", {}, "usage", usage),
                         *bad, ("session_end", {}, "signal", "session_end")]
        self.passing = ("stop_failure_overloaded", "stop_failure_server_error")

    def resets_at(self, row: int, value) -> str:
        path = os.path.join(self.folder, f"resets-{row}.jsonl")
        [entry] = self.fixtures["transcripts"]["stop_failure_usage_limit"]
        info = {**entry["apiErrorParams"]["rate_limit_info"], "resetsAt": value}
        with open(path, "w") as out:
            out.write(json.dumps({**entry, "apiErrorParams": {**entry["apiErrorParams"], "rate_limit_info": info}}) + "\n")
        return path

    def payload(self, name: str) -> dict:
        body = {k: v for k, v in self.fixtures["payloads"][name].items() if k != "recorded"}
        transcript = os.path.join(self.folder, f"{name}.jsonl")
        with open(transcript, "w") as out:
            for line in self.fixtures["transcripts"].get(name, []):
                out.write(json.dumps(line) + "\n")
        return {**body, "cwd": self.project, "transcript_path": transcript}

    def send(self, name: str, **changes) -> None:
        self.daemon.hook("/hook/session", {**self.payload(name), **changes})

    def edit(self, old: str, new: str) -> str:
        path = os.path.join(self.project, "calc.py")
        if not os.path.exists(path):
            with open(path, "w") as out:
                out.write("def total(rows):\n    return sum(rows)\n")
        body = {**self.payload("session_start"), "hook_event_name": "PreToolUse", "tool_name": "Edit",
                "tool_input": {"file_path": path, "old_string": old, "new_string": new}}
        reply = self.daemon.hook("/hook/pre-tool", body)
        return (reply.get("hookSpecificOutput") or {}).get("permissionDecisionReason", "")

    def claim(self, task: str) -> None:
        caller = {"session": self.session_id, "harness": "claude-code"}
        status, body = self.daemon.local("pastor_task", {"action": "claim", "task": task}, caller)
        assert status == 200, body

    def tool(self) -> dict:
        body = {**self.payload("session_start"), "tool_name": "Read", "tool_input": {"file_path": "README.md"}}
        self.daemon.hook("/hook/pre-tool", {**body, "hook_event_name": "PreToolUse"})
        return self.daemon.hook("/hook/post-tool", {**body, "hook_event_name": "PostToolUse"})

    def injected(self, answer: dict) -> str:
        return (answer.get("hookSpecificOutput") or {}).get("additionalContext", "")

    def park(self) -> dict:
        woke: dict = {}

        def wait() -> None:
            woke["text"] = self.daemon.hook("/hook/wait", self.payload("stop"), timeout=30)

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        woke["thread"] = thread
        return woke

    def allow_resume(self) -> None:
        with open(os.path.join(self.daemon.home, "resume.json"), "w") as out:
            json.dump([os.path.realpath(self.project)], out)

    def session_files(self) -> dict:
        found = {}
        for root in (self.folder, self.project):
            for name in sorted(os.listdir(root)):
                path = os.path.join(root, name)
                if os.path.isfile(path) and name != "claude.log":
                    with open(path, "rb") as file:
                        found[path] = file.read()
        return found

    def resumed_session(self, run: dict) -> str:
        return run["argv"][run["argv"].index("--resume") + 1]

    def forks(self) -> int:
        return sum("--fork-session" in run["argv"] for run in self.resumed())

    def resumed(self) -> list:
        if not os.path.exists(self.log):
            return []
        with open(self.log) as file:
            return [json.loads(line) for line in file]


DRIVERS = {"claude-code": ClaudeCodeDriver}


class AdapterConformance(unittest.TestCase):
    def setUp(self):
        self.adapter = adapters.load(ADAPTER)
        log_event("adapter.conformance", adapter=ADAPTER, test=self._testMethodName)
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], home=os.path.join(folder.name, "home"))
        self.addCleanup(self.daemon.close)
        self.harness = DRIVERS[ADAPTER](self.daemon, folder.name)
        patcher = mock.patch.dict(os.environ, self.harness.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def built(self, verb: str) -> None:
        when = self.adapter.VERBS[verb]
        if when != adapters.BUILT:
            self.skipTest(f"{ADAPTER} {verb} is a stub until {when}")

    def message(self, text: str, **wake) -> dict:
        return self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": self.harness.agent}], text, "normal",
                                **wake)

    def test_every_verb_is_built_or_named_a_stub(self):
        self.assertEqual(set(self.adapter.VERBS), set(adapters.VERBS))
        self.assertEqual([when for when in adapters.stubs(self.adapter).values() if not when.startswith("phase ")], [])

    def test_identify(self):
        self.built("identify")
        self.harness.send("session_start")
        card = self.hub.wait_for(lambda: self.hub.cards.get(self.harness.agent))
        self.assertEqual((card["owner"], card["harness"], card["kind"]), ("jan", ADAPTER, "local_harness"))

    def test_presence_from_recorded_payloads(self):
        self.built("presence")
        usage = f"/v1/agents/{self.harness.agent.replace('/', '%2F').replace('#', '%23')}/usage"
        for name, changes, kind, expected in self.harness.presence:
            with self.subTest(name, **changes):
                before = len(self.hub.called(usage))
                self.harness.send(name, **changes)
                if kind == "signal":
                    self.hub.wait_for(lambda: expected in self.hub.signals(self.harness.agent))
                else:
                    body = self.hub.wait_for(lambda: self.hub.called(usage)[before:])[0]["body"]
                    self.assertEqual((body["state"], body["resets_at_ms"], body["source"]), expected)
        posted = len(self.hub.called(usage))
        for passing in self.harness.passing:
            self.harness.send(passing)
        self.harness.send("session_start")
        self.hub.wait_for(lambda: self.hub.signals(self.harness.agent).count("session_start") == 2)
        self.assertEqual(len(self.hub.called(usage)), posted)

    def test_inject(self):
        self.built("inject")
        self.harness.send("session_start")
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": self.harness.agent}], "which db?")
        self.assertIn("which db?", self.hub.wait_for(lambda: self.harness.injected(self.harness.tool())))
        self.hub.wait_for(lambda: self.hub.receipts(message=sent["id"], state="delivered", via="tool_boundary_hook"))

    def test_wake_delivered_twice_is_claimed_once(self):
        self.built("wake")
        self.harness.send("session_start")
        woke = self.harness.park()
        self.hub.wait_for(lambda: self.harness.agent in [s["agent"] for s in self.daemon.daemon.status()["sessions"]
                                                        if s["waiting"]])
        self.message("a question whose wake expired", wake_ms=0)
        sent = self.message("which test database?", wake_ms=60000)
        wake = sent["wake"]
        self.hub.wake(self.harness.agent, sent["id"], wake["wake"])
        woke["thread"].join(15)
        self.assertIn("which test database?", woke.get("text", ""))
        self.assertNotIn("expired", woke.get("text", ""))
        self.assertEqual(self.hub.claimed, {wake["wake"]: self.harness.agent})
        self.assertEqual(len(self.hub.called(f"/v1/wakes/{wake['wake']}/claim")), 1)

    def test_resume_a_closed_session_the_owner_allowed(self):
        self.built("resume")
        self.harness.send("session_start")
        self.harness.send("session_end")
        self.hub.wait_for(lambda: "session_end" in self.hub.signals(self.harness.agent))
        self.message("are you there?", wake_ms=60000)
        self.hub.wait_for(lambda: self.daemon.daemon.state.cursor == self.hub.events[-1]["id"])
        time.sleep(0.5)
        self.assertEqual(self.harness.resumed(), [])
        self.harness.allow_resume()
        sent = self.message("which test database?", wake_ms=60000)
        wake = sent["wake"]
        runs = self.hub.wait_for(lambda: self.harness.resumed(), timeout=15)
        self.assertEqual(len(runs), 1)
        self.assertEqual(self.harness.resumed_session(runs[0]), self.harness.session_id)
        self.assertEqual(os.path.realpath(runs[0]["cwd"]), os.path.realpath(self.harness.project))
        self.assertIn("which test database?", runs[0]["stdin"])
        self.assertEqual(self.hub.claimed.get(wake["wake"]), self.harness.agent)
        self.hub.wait_for(lambda: self.hub.receipts(message=sent["id"], state="delivered", via="resume"))
        self.hub.wait_for(lambda: not self.daemon.daemon._resuming, timeout=10)

    def test_intent_asks_before_an_edit_and_denies_with_the_holders_note(self):
        self.built("intent")
        self.harness.send("session_start")
        self.harness.claim("t_conformance")
        self.assertEqual(self.harness.edit("sum(rows)", "sum(rows) or 0"), "")
        self.hub.intent_denial = "Pastor: calc.py#total is held by task t_held (jesus/a)."
        self.assertEqual(self.harness.edit("sum(rows)", "sum(rows) or 0"), self.hub.intent_denial)
        self.harness.tool()
        asked = self.hub.called("/v1/intents/request")
        self.assertEqual([(c["body"]["task"], c["body"]["edits"]) for c in asked],
                         [("t_conformance", [{"file": "calc.py", "regions": ["total"]}])] * 2)

    def test_fork_ask_answers_once_and_never_writes_to_the_asked_session(self):
        self.built("fork_ask")
        self.harness.send("session_start")
        self.hub.wait_for(lambda: self.hub.cards.get(self.harness.agent))
        before = self.harness.session_files()
        asked = self.hub.ask(self.harness.agent, "how did you build the retry backoff?")
        answered = self.hub.wait_for(lambda: self.hub.called(f"/v1/asks/{asked['ask']}/answer"), timeout=15)
        self.hub.ask(self.harness.agent, "how did you build the retry backoff?", asked["wake"], asked["ask"])
        self.hub.wait_for(lambda: len(self.hub.called(f"/v1/wakes/{asked['wake']}/claim")) == 2)
        time.sleep(0.5)
        self.assertEqual(len(self.hub.called(f"/v1/asks/{asked['ask']}/answer")), 1)
        self.assertTrue(answered[0]["body"]["text"])
        self.assertEqual(self.hub.claimed, {asked["wake"]: self.harness.agent})
        self.assertEqual(self.harness.session_files(), before)
        self.assertEqual(self.harness.forks(), 1)

    def test_board_verbs(self):
        self.built("board_verbs")
        self.assertEqual(set(self.adapter.board_verbs()), set(adapters.BOARD))


if __name__ == "__main__":
    unittest.main()
