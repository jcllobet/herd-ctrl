import os
import time
import unittest
from unittest import mock

from contract.platform import now_ms
from hub import conflicts
from tests.task_support import JAN, JESUS, SPACE, TaskHubCase


class LadderTest(TaskHubCase):
    def _claim_for(self, agent: str, _owner: str, title: str) -> dict:
        created = self.ok("/v1/tasks", {"text": title}, self.tokens[agent])
        taken = self.ok(f"/v1/tasks/{created['id']}/claim", {}, self.tokens[agent])
        return {"task": created["id"], "board_task": created["board_task"], "claim": taken["claim"]}

    def _open_overlap(self, t1: dict, t2: dict, file: str, region: str) -> str:
        self.assertTrue(
            self.ok("/v1/intents/request",
                    {"task": t1["task"], "claim": t1["claim"], "edits": [{"file": file, "regions": [region]}]},
                    self.tokens[JESUS])["granted"]
        )
        denied = self.ok("/v1/intents/request",
                         {"task": t2["task"], "claim": t2["claim"], "edits": [{"file": file, "regions": [region]}]},
                         self.tokens[JAN])
        self.assertFalse(denied["granted"])
        return denied["coordination"]

    def test_owner_call_accepted_and_contested_debate_agreed(self):
        t1 = self._claim_for(JESUS, "jesus", "Owner task")
        t2 = self._claim_for(JAN, "jan", "Other task")

        # 1) Clash -> owner decides -> other agent accepts.
        cid = self._open_overlap(t1, t2, "src/a.py", "fn1")
        # OwnerDecidesFirst: cannot argue directly from plans.
        self.assertEqual(self.hub.post(f"/v1/coordinations/{cid}/act", {"act": "argue", "text": "x"},
                                       self.tokens[JAN])[0], 409)
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "clash"}, self.tokens[JESUS])
        # Only holder makes owner_call.
        self.assertEqual(self.hub.post(f"/v1/coordinations/{cid}/act", {"act": "owner_call", "text": "mine"},
                                       self.tokens[JAN])[0], 403)
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "owner_call", "text": "keep sync API"}, self.tokens[JESUS])
        settled = self.ok(f"/v1/coordinations/{cid}/act", {"act": "accept"}, self.tokens[JAN])
        self.assertEqual((settled["phase"], settled["outcome"], settled["humans_asked"]), ("settled", "owner_call", False))

        # 2) Clash -> owner decides -> contested -> debate -> agreed.
        cid2 = self._open_overlap(t1, t2, "src/a.py", "fn2")
        self.ok(f"/v1/coordinations/{cid2}/act", {"act": "clash"}, self.tokens[JAN])
        self.ok(f"/v1/coordinations/{cid2}/act", {"act": "owner_call", "text": "v1"}, self.tokens[JESUS])
        deb = self.ok(f"/v1/coordinations/{cid2}/act", {"act": "contest", "text": "breaks callers"}, self.tokens[JAN])
        self.assertEqual((deb["phase"], deb["rounds"], deb["humans_asked"]), ("debate", 0, False))
        self.ok(f"/v1/coordinations/{cid2}/act", {"act": "argue", "text": "keep v1 with alias"}, self.tokens[JESUS])
        agreed = self.ok(f"/v1/coordinations/{cid2}/act", {"act": "agree", "text": "alias works"}, self.tokens[JAN])
        self.assertEqual((agreed["phase"], agreed["outcome"], agreed["humans_asked"]),
                         ("settled", "debate_agreed", False))

    def test_debate_exhaustion_asks_owners_once_when_pareto_off_and_override_settles(self):
        t1 = self._claim_for(JESUS, "jesus", "Owner task")
        t2 = self._claim_for(JAN, "jan", "Other task")
        cid = self._open_overlap(t1, t2, "src/b.py", "work")
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "clash"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "owner_call", "text": "option A"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "contest", "text": "prefer B"}, self.tokens[JAN])

        for r in range(3):
            self.ok(f"/v1/coordinations/{cid}/act", {"act": "argue", "text": f"A-{r}"}, self.tokens[JESUS])
            after = self.ok(f"/v1/coordinations/{cid}/act", {"act": "argue", "text": f"B-{r}"}, self.tokens[JAN])

        self.assertEqual((after["phase"], after["rounds"], after["humans_asked"], after["decider"]),
                         ("owners_asked", 3, True, "owners"))
        # Pareto is off, so judge_pick is refused.
        self.assertEqual(self.hub.post(f"/v1/coordinations/{cid}/act", {"act": "judge_pick", "text": "A"},
                                       self.tokens[JESUS])[0], 409)

        # Owner override settles it.
        decided = self.ok(f"/v1/decisions/{cid}/override", {"choice": "option A", "reason": "simpler"},
                          self.hub.owner_tokens["jesus"])
        self.assertEqual((decided["phase"], decided["outcome"], decided["decider"], decided["resolutions"]),
                         ("settled", "owners_decided", "jesus", 1))
        # Second override is refused (SettledOnce).
        self.assertEqual(self.hub.post(f"/v1/decisions/{cid}/override", {"choice": "option B"},
                                       self.hub.owner_tokens["jan"])[0], 409)

    def test_debate_deadline_and_owners_silent_24h_leaves_owners_call_standing(self):
        t1 = self._claim_for(JESUS, "jesus", "Owner task")
        t2 = self._claim_for(JAN, "jan", "Other task")
        cid = self._open_overlap(t1, t2, "src/c.py", "run")
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "clash"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "owner_call", "text": "keep default"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid}/act", {"act": "contest", "text": "no"}, self.tokens[JAN])

        # Expire debate deadline -> tick moves to owners_asked.
        with self.hub.db.connect() as db:
            db.execute("UPDATE coordinations SET debate_deadline_ms = ? WHERE id = ?", (now_ms() - 1, cid))
            db.commit()
        conflicts.tick(self.hub.db)
        mid = self.get(f"/v1/coordinations/{cid}", self.tokens[JESUS])
        self.assertEqual((mid["phase"], mid["humans_asked"]), ("owners_asked", True))

        # Expire 24h owner silence -> tick settles leaving holder's call standing.
        with self.hub.db.connect() as db:
            db.execute("UPDATE coordinations SET owners_asked_ms = ? WHERE id = ?",
                       (now_ms() - conflicts.owner_silence_ms() - 1, cid))
            db.commit()
        conflicts.tick(self.hub.db)
        final = self.get(f"/v1/coordinations/{cid}", self.tokens[JESUS])
        self.assertEqual((final["phase"], final["outcome"], final["decider"], final["summary"]),
                         ("settled", "owner_call_silent", JESUS, "keep default"))

    def test_pareto_flag_on_routes_deadlock_to_judge_without_asking_humans(self):
        with mock.patch.dict(os.environ, {"PASTOR_PARETO_ENABLED": "true", "PASTOR_LADDER_ROUNDS": "1"}):
            t1 = self._claim_for(JESUS, "jesus", "Owner task")
            t2 = self._claim_for(JAN, "jan", "Other task")
            cid = self._open_overlap(t1, t2, "src/d.py", "score")
            self.ok(f"/v1/coordinations/{cid}/act", {"act": "clash"}, self.tokens[JESUS])
            self.ok(f"/v1/coordinations/{cid}/act", {"act": "owner_call", "text": "A"}, self.tokens[JESUS])
            self.ok(f"/v1/coordinations/{cid}/act", {"act": "contest", "text": "B"}, self.tokens[JAN])
            self.ok(f"/v1/coordinations/{cid}/act", {"act": "argue", "text": "A1"}, self.tokens[JESUS])
            after = self.ok(f"/v1/coordinations/{cid}/act", {"act": "argue", "text": "B1"}, self.tokens[JAN])
            self.assertEqual((after["phase"], after["humans_asked"], after["decider"]), ("pareto", False, "judge"))
            picked = self.ok(f"/v1/coordinations/{cid}/act", {"act": "judge_pick", "text": "B wins CI"},
                             self.tokens[JESUS])
            self.assertEqual((picked["phase"], picked["outcome"], picked["humans_asked"]),
                             ("settled", "pareto_picked", False))

    def test_ten_scripted_overlaps_settle_with_exactly_one_owner_prompt(self):
        t1 = self._claim_for(JESUS, "jesus", "Main feature")
        t2 = self._claim_for(JAN, "jan", "Parallel feature")
        outcomes = []
        prompted = 0

        # 4 apart
        for i in range(4):
            t0 = time.monotonic()
            cid = self._open_overlap(t1, t2, f"src/apart_{i}.py", "fn")
            self.assertLess(time.monotonic() - t0, 2.0)
            res = self.ok(f"/v1/coordinations/{cid}/act", {"act": "apart", "text": "separate"}, self.tokens[JAN])
            outcomes.append(res["outcome"])
            prompted += int(res["humans_asked"])

        # 3 shared shape
        for i in range(3):
            cid = self._open_overlap(t1, t2, f"src/shape_{i}.py", "fn")
            res = self.ok(f"/v1/coordinations/{cid}/act", {"act": "shape", "text": "compatible"}, self.tokens[JESUS])
            outcomes.append(res["outcome"])
            prompted += int(res["humans_asked"])

        # 3 clashes: 1 accepted owner call, 1 debate agreed, 1 contested to deadline -> owners asked
        cid_accept = self._open_overlap(t1, t2, "src/clash_0.py", "fn")
        self.ok(f"/v1/coordinations/{cid_accept}/act", {"act": "clash"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid_accept}/act", {"act": "owner_call", "text": "mine"}, self.tokens[JESUS])
        r0 = self.ok(f"/v1/coordinations/{cid_accept}/act", {"act": "accept"}, self.tokens[JAN])
        outcomes.append(r0["outcome"])
        prompted += int(r0["humans_asked"])

        cid_agree = self._open_overlap(t1, t2, "src/clash_1.py", "fn")
        self.ok(f"/v1/coordinations/{cid_agree}/act", {"act": "clash"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid_agree}/act", {"act": "owner_call", "text": "mine"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid_agree}/act", {"act": "contest", "text": "why"}, self.tokens[JAN])
        r1 = self.ok(f"/v1/coordinations/{cid_agree}/act", {"act": "agree", "text": "ok"}, self.tokens[JAN])
        outcomes.append(r1["outcome"])
        prompted += int(r1["humans_asked"])

        cid_deadlock = self._open_overlap(t1, t2, "src/clash_2.py", "fn")
        self.ok(f"/v1/coordinations/{cid_deadlock}/act", {"act": "clash"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid_deadlock}/act", {"act": "owner_call", "text": "A"}, self.tokens[JESUS])
        self.ok(f"/v1/coordinations/{cid_deadlock}/act", {"act": "contest", "text": "B"}, self.tokens[JAN])
        for r in range(3):
            self.ok(f"/v1/coordinations/{cid_deadlock}/act", {"act": "argue", "text": f"A{r}"}, self.tokens[JESUS])
            self.ok(f"/v1/coordinations/{cid_deadlock}/act", {"act": "argue", "text": f"B{r}"}, self.tokens[JAN])
        r2 = self.ok(f"/v1/decisions/{cid_deadlock}/override", {"choice": "A"}, self.hub.owner_tokens["jesus"])
        outcomes.append(r2["outcome"])
        prompted += int(r2["humans_asked"])

        self.assertEqual(len(outcomes), 10)
        self.assertEqual(prompted, 1)


if __name__ == "__main__":
    unittest.main()
