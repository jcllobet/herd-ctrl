import unittest
from unittest import mock

from pastor.hub import conflicts
from tests.support import LiveHub
from tests.test_conflicts import CLAUDE, CODEX, FILE, SPACE, THIRD, FakeDecisions

SIGNATURE = {"file": FILE, "symbol": "refund", "kind": "signature", "base_hash": "b0"}


class OpenConflictFlowTest(unittest.TestCase):
    def setUp(self):
        self.hub = LiveHub(ticks=[("conflicts.tick", conflicts.tick)])
        self.addCleanup(self.hub.close)
        self.decisions = FakeDecisions(self.hub.db)
        patch = mock.patch("pastor.hub.decisions.open_decision", self.decisions.open_decision)
        patch.start()
        self.addCleanup(patch.stop)
        self.tokens = {agent: self.hub.register(agent.split("/")[0], agent, space=SPACE) for agent in (CODEX, CLAUDE, THIRD)}

    def touch(self, agent, body=SIGNATURE, **extra):
        status, hold = self.hub.post("/v1/touches", {**body, **extra}, self.tokens[agent])
        self.assertEqual(status, 200, hold)
        return hold

    def events(self, *types):
        events = []
        with self.hub.stream(self.hub.frontend_tokens["jan"], space=SPACE, timeout=0.3) as stream:
            while True:
                try:
                    frame = stream.next()
                except OSError:
                    return [e for e in events if e["type"] in types]
                if "event" in frame:
                    events.append(frame["event"])

    def test_second_mover_opens_one_thread_and_one_first_come_decision(self):
        self.touch(CODEX)
        hold = self.touch(CLAUDE, denied="Pastor held this edit.")
        kinds = [e["type"] for e in self.events("coding.touch", "coding.edit_denied", "thread.opened", "decision.opened",
                                                "coding.conflict_opened", "coding.conflict_state")]
        self.assertEqual(kinds, ["coding.touch", "coding.edit_denied", "thread.opened", "decision.opened",
                                 "coding.conflict_opened", "coding.conflict_state"])
        opened, = self.events("coding.conflict_opened")
        thread, = self.events("thread.opened")
        decision, = self.events("decision.opened")
        self.assertEqual((opened["data"]["first"], opened["data"]["second"], opened["thread"]),
                         (CODEX, CLAUDE, thread["data"]["id"]))
        self.assertEqual((thread["data"]["app"], [(p["agent"], p["role"]) for p in thread["data"]["participants"]]),
                         ("coding.conflict", [(CODEX, "party"), (CLAUDE, "party")]))
        self.assertEqual((decision["thread"], decision["data"]["mode"], decision["data"]["controller"]),
                         (thread["data"]["id"], "first_come", CODEX))
        self.assertEqual([(h["allowed"], h["thread"]) for h in hold["holds"]], [(CODEX, thread["data"]["id"])])

    def test_a_conflict_already_open_is_joined_never_reopened(self):
        self.touch(CODEX)
        self.touch(CLAUDE, denied="held")
        self.touch(CLAUDE, denied="held")
        self.touch(THIRD, denied="held")
        self.assertEqual(len(self.events("coding.conflict_opened")), 1)
        self.assertEqual(len(self.events("thread.opened")), 1)
        joined, = self.events("thread.participant_joined")
        self.assertEqual(joined["data"], {"agent": THIRD, "role": "observer"})
        status, hold = self.hub.post("/v1/hold", {}, self.tokens[THIRD])
        self.assertEqual((status, [h["allowed"] for h in hold["holds"]]), (200, [CODEX]))

    def test_one_agent_editing_again_never_conflicts_with_itself(self):
        self.touch(CODEX)
        self.touch(CODEX, base_hash="b1")
        self.touch(CODEX, denied="a stale verdict")
        self.assertEqual(self.events("coding.conflict_opened"), [])

    def test_only_agents_post_touches_and_bodies_are_checked(self):
        for token in (self.hub.owner_tokens["jan"], self.hub.frontend_tokens["jan"]):
            self.assertEqual(self.hub.post("/v1/touches", SIGNATURE, token)[0], 403)
        self.assertEqual(self.hub.post("/v1/touches", SIGNATURE, None)[0], 401)
        for bad in ({**SIGNATURE, "kind": "rename"}, {**SIGNATURE, "denied": ""}, {**SIGNATURE, "agent": CLAUDE}):
            status, body = self.hub.post("/v1/touches", bad, self.tokens[CODEX])
            self.assertEqual((status, body["error"]), (400, "invalid_input"), bad)
        self.assertEqual(self.hub.post("/v1/hold", {"files": [7]}, self.tokens[CODEX])[0], 400)

    def test_hold_lists_only_the_files_asked_for(self):
        self.touch(CODEX)
        self.touch(CODEX, {**SIGNATURE, "file": "src/export.py", "symbol": "export"})
        status, hold = self.hub.post("/v1/hold", {"files": ["src/export.py"]}, self.tokens[CLAUDE])
        self.assertEqual((status, hold["agent"], [h["symbol"] for h in hold["holds"]]), (200, CLAUDE, ["export"]))


if __name__ == "__main__":
    unittest.main()
