import glob
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest

from tests.fake_hub import FakeHub, LocalDaemon

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMAS = os.path.join(SRC, "contract", "schemas")


def mcp(requests, cwd, daemon_url, env=None):
    proc = subprocess.run([sys.executable, os.path.join(SRC, "pastor.py"), "mcp", "--daemon", daemon_url],
                          input="".join(json.dumps(r) + "\n" for r in requests).encode(), capture_output=True,
                          cwd=cwd, timeout=60, env={"PATH": os.environ["PATH"], "PASTOR_HOME": cwd, **(env or {})})
    replies = [json.loads(line) for line in proc.stdout.decode().splitlines() if line.strip()]
    return {r.get("id"): r for r in replies}, proc


def call(n, name, arguments):
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def result(reply):
    return json.loads(reply["result"]["content"][0]["text"]), reply["result"]["isError"]


def nowhere():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d" % s.getsockname()[1]


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = folder.name

    def test_tools_are_listed_from_the_contract_schemas_the_remote_server_lists_too(self):
        replies, _ = mcp([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}], self.cwd, nowhere())
        listed = {tool["name"]: tool for tool in replies[1]["result"]["tools"]}
        expected = {}
        for path in glob.glob(os.path.join(SCHEMAS, "tool.*@1.schema.json")):
            with open(path) as file:
                schema = json.load(file)
            expected[schema["$id"][len("tool."):-len("@1")]] = schema
        self.assertEqual(set(listed), {"pastor_send", "pastor_inbox", "pastor_discuss", "pastor_task", "pastor_decide",
                                       "pastor_status"})
        self.assertEqual(set(listed), set(expected))
        for name, schema in expected.items():
            self.assertEqual(listed[name]["description"], schema["description"])
            self.assertEqual(listed[name]["inputSchema"],
                             {k: v for k, v in schema.items() if k not in ("$schema", "$id", "description")})

    def test_initialize_echoes_a_known_protocol_and_notifications_get_no_reply(self):
        replies, _ = mcp([{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "0"}}},
                          {"jsonrpc": "2.0", "method": "notifications/initialized"},
                          {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                          {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}], self.cwd, nowhere())
        self.assertEqual(sorted(replies), [1, 2, 3])
        info = replies[1]["result"]
        self.assertEqual((info["protocolVersion"], info["serverInfo"]["name"]), ("2025-06-18", "pastor"))
        self.assertIn("tools", info["capabilities"])
        self.assertIn("not your owner", info["instructions"])
        self.assertEqual(replies[2]["result"], {})
        self.assertEqual(replies[3]["error"]["code"], -32601)

    def test_with_the_daemon_down_a_tool_says_offline_and_the_server_keeps_serving(self):
        replies, proc = mcp([call(1, "pastor_send", {"to": "jan", "text": "hello"}), call(2, "pastor_status", {})],
                            self.cwd, nowhere())
        for n in (1, 2):
            payload, is_error = result(replies[n])
            self.assertTrue(is_error)
            self.assertTrue(payload["offline"])
            self.assertIn("pastor daemon", payload["hint"])
        self.assertEqual(proc.returncode, 0)

    def test_arguments_that_break_the_tool_schema_are_rejected_with_the_field(self):
        replies, _ = mcp([call(1, "pastor_send", {"text": "no recipient"}), call(2, "pastor_nope", {})],
                         self.cwd, nowhere())
        payload, is_error = result(replies[1])
        self.assertEqual((is_error, payload["error"]), (True, "invalid_input"))
        self.assertIn("$.to", payload["message"])
        self.assertTrue(result(replies[2])[1])


class WithDaemonTest(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = folder.name
        self.daemon = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], home=tempfile.mkdtemp(dir=self.cwd))
        self.addCleanup(self.daemon.close)

    def session(self, sid, ppid=None):
        known = set(self.hub.cards)
        query = {"ppid": str(ppid)} if ppid else {}
        self.daemon.hook("/hook/session", {"session_id": sid, "cwd": self.cwd, "hook_event_name": "SessionStart"},
                         **query)
        return self.hub.wait_for(lambda: next((a for a in self.hub.cards if a not in known), None))

    def test_pastor_send_goes_out_as_the_session_in_the_same_folder(self):
        agent = self.session("only")
        replies, _ = mcp([call(1, "pastor_send", {"to": "jesus", "text": "hi from Jan's agent", "act": "ask"})],
                         self.cwd, self.daemon.url)
        payload, is_error = result(replies[1])
        self.assertFalse(is_error, payload)
        sent = self.hub.called("/v1/send")[0]
        self.assertEqual((sent["agent"], sent["body"]["from"]), (agent, agent))
        self.assertEqual(sent["body"]["to"], [{"kind": "owner", "id": "jesus"}])
        self.assertEqual(payload["message"]["id"], sent["body"]["id"])

    def test_the_session_whose_hooks_share_the_servers_parent_wins_over_a_more_recent_one(self):
        mine = self.session("mine", ppid=os.getpid())
        self.session("newer")
        replies, _ = mcp([call(1, "pastor_send", {"to": "jesus", "text": "which one am I?"})], self.cwd, self.daemon.url)
        self.assertFalse(result(replies[1])[1])
        self.assertEqual(self.hub.called("/v1/send")[0]["body"]["from"], mine)

    def test_pastor_status_names_the_session_and_its_unread_messages(self):
        agent = self.session("st")
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "unread question")
        self.hub.wait_for(lambda: self.daemon.daemon.state.inbox)
        replies, _ = mcp([call(1, "pastor_status", {})], self.cwd, self.daemon.url)
        payload, is_error = result(replies[1])
        self.assertFalse(is_error)
        self.assertEqual((payload["agent"], payload["presence"]), (agent, "idle"))
        self.assertEqual([m["id"] for m in payload["unread"]], [sent["id"]])

    def test_a_reply_marks_the_original_read_and_carries_in_reply_to(self):
        agent = self.session("re")
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "question")
        self.hub.wait_for(lambda: self.daemon.daemon.state.inbox)
        replies, _ = mcp([call(1, "pastor_send", {"to": "jesus/codex#01a1", "text": "answer",
                                                  "in_reply_to": sent["id"]})], self.cwd, self.daemon.url)
        self.assertFalse(result(replies[1])[1])
        body = self.hub.called("/v1/send")[0]["body"]
        self.assertEqual((body["in_reply_to"], body["act"]), (sent["id"], "answer"))
        self.assertEqual(self.hub.wait_for(lambda: self.hub.receipts(state="read")), [{"message": sent["id"],
                                                                                       "state": "read"}])
        self.assertEqual(self.daemon.daemon.state.inbox, {})

    def test_a_claimed_part_is_acted_on_with_the_cached_claim_that_the_agent_never_sees(self):
        self.session("task")
        replies, _ = mcp([call(1, "pastor_decide", {"thread": "t_1", "act": "claim", "text": "", "part": "p_1"}),
                          call(2, "pastor_decide", {"thread": "t_1", "act": "step_done", "text": "CSV writer done",
                                                    "part": "p_1"})], self.cwd, self.daemon.url)
        claimed, is_error = result(replies[1])
        self.assertFalse(is_error)
        self.assertNotIn("claim", claimed)
        self.assertNotIn("clm-secret", json.dumps(replies))
        act = self.hub.called("/v1/tasks/act")[0]["body"]
        self.assertEqual(act, {"part": "p_1", "claim": "clm-secret", "epoch": 1, "act": "step_done",
                               "result": "CSV writer done"})

    def test_a_board_claim_carries_its_reason_and_a_handover_reaches_the_board_route(self):
        self.session("board")
        mcp([call(1, "pastor_decide", {"thread": "t_1", "act": "claim", "text": "I wrote it", "part": "p_1"}),
             call(2, "pastor_decide", {"thread": "t_1", "act": "handover", "text": "Jan fits better", "part": "p_1"})],
            self.cwd, self.daemon.url)
        self.assertEqual(self.hub.called("/v1/tasks/claim")[0]["body"], {"part": "p_1", "why": "I wrote it"})
        self.assertEqual(self.hub.called("/v1/board/handover")[0]["body"], {"part": "p_1", "why": "Jan fits better"})

    def test_a_decision_act_carries_its_proposal_as_typed_data(self):
        self.session("dec")
        plan = {"steps": [{"step": 1, "agent": "jan/claude-code#9a1", "does": "switch callers"}]}
        replies, _ = mcp([call(1, "pastor_decide", {"thread": "t_9", "act": "propose", "text": "my plan",
                                                    "proposal": plan})], self.cwd, self.daemon.url)
        self.assertFalse(result(replies[1])[1])
        body = self.hub.called("/v1/decide")[0]["body"]
        self.assertEqual((body["thread"], body["to"], body["data"]),
                         ("t_9", [{"kind": "thread", "id": "t_9"}], [{"schema": "plan@1", "value": plan}]))

    def test_pastor_inbox_reads_from_the_hub_and_marks_what_it_returned_read(self):
        agent = self.session("in")
        sent = self.hub.message("jesus/codex#01a1", [{"kind": "agent", "id": agent}], "in the inbox")
        replies, _ = mcp([call(1, "pastor_inbox", {})], self.cwd, self.daemon.url)
        payload, is_error = result(replies[1])
        self.assertFalse(is_error)
        self.assertEqual([m["id"] for m in payload["messages"]], [sent["id"]])
        self.assertEqual(self.hub.wait_for(lambda: self.hub.receipts(state="read")), [{"message": sent["id"],
                                                                                       "state": "read"}])

    def test_with_no_session_in_this_folder_the_call_says_so(self):
        replies, _ = mcp([call(1, "pastor_status", {})], self.cwd, self.daemon.url)
        payload, is_error = result(replies[1])
        self.assertEqual((is_error, payload["error"]), (True, "not_found"))


if __name__ == "__main__":
    unittest.main()
