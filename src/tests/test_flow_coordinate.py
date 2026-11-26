import time
import unittest

from hub import conflicts
from hub.db import transaction
from tests.task_support import JAN, JESUS, SPACE, TaskHubCase


class CoordinateTest(TaskHubCase):
    def _claim_for(self, agent: str, _owner: str, title: str) -> dict:
        created = self.ok("/v1/tasks", {"text": title}, self.tokens[agent])
        taken = self.ok(f"/v1/tasks/{created['id']}/claim", {}, self.tokens[agent])
        return {"task": created["id"], "board_task": created["board_task"], "claim": taken["claim"]}

    def _request(self, agent: str, held: dict, file: str, region: str) -> dict:
        return self.ok(
            "/v1/intents/request",
            {"task": held["task"], "claim": held["claim"], "edits": [{"file": file, "regions": [region]}]},
            self.tokens[agent],
        )

    def test_intent_denial_opens_coordination_and_settles_apart_or_shared_shape(self):
        t1 = self._claim_for(JESUS, "jesus", "Task A")
        t2 = self._claim_for(JAN, "jan", "Task B")
        self.assertTrue(self._request(JESUS, t1, "src/pay.py", "refund")["granted"])

        started = time.monotonic()
        denied = self._request(JAN, t2, "src/pay.py", "refund")
        elapsed = time.monotonic() - started
        self.assertFalse(denied["granted"])
        self.assertLess(elapsed, 2.0)
        cid = denied["coordination"]

        coord = self.get(f"/v1/coordinations/{cid}", self.tokens[JESUS])
        self.assertEqual((coord["phase"], coord["task"], coord["humans_asked"]), ("plans", t1["task"], False))
        self.assertEqual(coord["parties"], [JESUS, JAN])
        conflicts.tick(self.hub.db)
        self.assertEqual(self.board.message(t1["board_task"])["labels"].get("pastor.decision"), cid)

        # Both agents share plans, then settle with shared shape — never escalates to ladder or humans.
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "plan", "text": "add fee arg"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "plan", "text": "pass fee=0"}, self.tokens[JAN])
        settled = self.ok(f"/v1/coordinations/{cid}/act", {"act": "shape", "text": "refund(amount, fee=0)"},
                          self.tokens[JESUS])
        self.assertEqual((settled["phase"], settled["outcome"], settled["humans_asked"], settled["resolutions"]),
                         ("settled", "shared_shape", False, 1))
        self.assertNotIn("pastor.decision", self.board.message(t1["board_task"])["labels"])

        # SettledOnce: further actions are refused.
        status, _ = self.hub.post(f"/v1/coordinations/{cid}/act", {"act": "clash"}, self.tokens[JAN])
        self.assertEqual(status, 409)

        # Second overlap settles apart.
        self.assertTrue(self._request(JESUS, t1, "src/pay.py", "export")["granted"])
        denied2 = self._request(JAN, t2, "src/pay.py", "export")
        cid2 = denied2["coordination"]
        apart = self.ok(f"/v1/coordinations/{cid2}/act", {"act": "apart", "text": "Jan moves to helper()"},
                        self.tokens[JAN])
        self.assertEqual((apart["phase"], apart["outcome"], apart["humans_asked"]), ("settled", "apart", False))

    def test_third_agent_joins_existing_open_coordination_and_redeny_is_idempotent(self):
        third = "jan/claude-code#2"
        card = {"agent": third, "owner": "jan", "space": SPACE, "kind": "local_harness", "harness": "claude-code"}
        self.tokens[third] = self.ok("/v1/agents/register", card, self.hub.owner_tokens["jan"])["token"]
        self.ok("/v1/agents/signal", {"signal": "session_start"}, self.tokens[third])

        t1 = self._claim_for(JESUS, "jesus", "Task 1")
        t2 = self._claim_for(JAN, "jan", "Task 2")
        t3 = self._claim_for(third, "jan", "Task 3")
        self.assertTrue(self._request(JESUS, t1, "src/core.py", "run")["granted"])

        c1 = self._request(JAN, t2, "src/core.py", "run")["coordination"]
        c1_again = self._request(JAN, t2, "src/core.py", "run")["coordination"]
        self.assertEqual(c1, c1_again)

        c3 = self._request(third, t3, "src/core.py", "run")["coordination"]
        self.assertEqual(c3, c1)
        coord = self.get(f"/v1/coordinations/{c1}", self.tokens[third])
        self.assertEqual(coord["parties"], [JESUS, JAN, third])

    def test_same_task_clash_skips_debate_and_settles_as_owner_call(self):
        t1 = self._claim_for(JESUS, "jesus", "Shared task")
        with transaction(self.hub.db) as tx:
            coord = conflicts.open_from_denial(
                tx,
                space=SPACE,
                holder_task=t1["task"],
                holder_agent=JESUS,
                requester_task=t1["task"],
                requester_agent=JAN,
                file="src/core.py",
                region="run",
                note="same task sub-edit",
            )
        self.assertEqual((coord["phase"], coord["outcome"], coord["same_task"], coord["humans_asked"]),
                         ("settled", "owner_call", True, False))


if __name__ == "__main__":
    unittest.main()
