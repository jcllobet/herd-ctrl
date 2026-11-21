import unittest

from contract.platform import new_id
from tests.support import LiveHub
from tests.test_conflicts import logged

CODEX, CLAUDE = "jesus/codex#01a1", "jan/claude-code#9a1"
PLAN = {"steps": [{"step": 1, "agent": CODEX, "does": "add reason to refund()", "refs": ["src/payments.py#refund"]},
                  {"step": 2, "agent": CLAUDE, "does": "switch export to the new refund()"}]}


class DecisionActsAreMessagesTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub()
        self.addCleanup(self.hub.close)
        self.tokens = {agent: self.hub.register(agent.split("/")[0], agent, space="demo") for agent in (CODEX, CLAUDE)}
        for token in self.tokens.values():
            self.hub.post("/v1/agents/signal", {"signal": "session_start"}, token)
        status, opened = self.hub.post("/v1/threads/open", {"app": "discuss", "topic": "How does refund() change?",
                                                            "with": [CLAUDE]}, self.tokens[CODEX])
        self.assertEqual(status, 200, opened)
        self.thread = opened["thread"]["id"]

    def act(self, agent, act, text, data=None):
        envelope = {"id": new_id(), "from": agent, "to": [{"kind": "thread", "id": self.thread}], "thread": self.thread,
                    "act": act, "text": text}
        if data:
            envelope["data"] = [{"schema": "plan@1", "value": data}]
        status, decision = self.hub.post("/v1/decide", envelope, self.tokens[agent])
        self.assertEqual(status, 200, decision)
        return envelope, decision

    def inbox(self, agent):
        status, body = self.hub.post("/v1/inbox", {}, self.tokens[agent])
        self.assertEqual(status, 200, body)
        return {m["id"]: m for m in body["messages"]}

    def test_each_act_is_stored_once_shown_in_the_thread_and_handed_to_the_other_party(self):
        acts = [self.act(CODEX, "share_context", "Jesus needs a reason on every refund."),
                self.act(CLAUDE, "share_context", "Jan's export reads refund() positionally."),
                self.act(CODEX, "propose", "Add reason last, with a default.", PLAN)]
        envelope, decision = self.act(CLAUDE, "accept", "Agreed.")
        acts.append((envelope, decision))
        self.assertEqual(decision["phase"], "agreed")
        status, shown = self.hub.post("/v1/threads/show", {"thread": self.thread}, self.hub.owner_tokens["jan"])
        self.assertEqual(status, 200, shown)
        self.assertEqual([(m["id"], m["act"], m["from"]) for m in shown["messages"]],
                         [(e["id"], e["act"], e["from"]) for e, _ in acts])
        to_jan, to_jesus = self.inbox(CLAUDE), self.inbox(CODEX)
        for envelope, _ in acts:
            other = to_jan if envelope["from"] == CODEX else to_jesus
            self.assertIn(envelope["id"], other)
            self.assertIn(f"act {envelope['act']}:\n<<<PASTOR_DATA\n{envelope['text']}\nPASTOR_DATA>>>",
                          other[envelope["id"]]["framed"])
        self.assertEqual(to_jan[acts[2][0]["id"]]["data"], [{"schema": "plan@1", "value": PLAN}])

    def test_sending_one_act_twice_makes_one_message_and_one_act(self):
        envelope, _ = self.act(CODEX, "share_context", "Jesus needs a reason on every refund.")
        status, again = self.hub.post("/v1/decide", envelope, self.tokens[CODEX])
        self.assertEqual(status, 200, again)
        self.assertEqual([e["data"]["id"] for e in logged(self.hub.db, "message.sent")], [envelope["id"]])
        self.assertEqual([e["data"]["message"] for e in logged(self.hub.db, "decision.act")], [envelope["id"]])


if __name__ == "__main__":
    unittest.main()
