import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from typing import List, Optional
from unittest import mock

from boardlink import Board
from hub import conflicts
from hub.db import open_db, transaction
from hub.events import append
from tests.fake_board import FakeBoard
from hub.registry import Caller, record_signal, register_agent
from contract.platform import fake_clock, new_id, now_ms

SPACE = "github.com/jcllobet/pastor-ai"
CODEX, CLAUDE, THIRD = "jesus/codex#01a1", "jan/claude-code#9a1", "jan/codex#7c3"
FILE = "src/payments.py"
MINUTE = 60_000


class FakeDecisions:
    def __init__(self, db):
        self.db = db
        self.opened: List[dict] = []

    def open_decision(self, tx, *, thread, question, mode="peers", mode_set_by="default", controller=None):
        now = now_ms()
        space = tx.execute("SELECT space FROM threads WHERE id = ?", (thread,)).fetchone()[0]
        decision = {"id": new_id("d_"), "thread": thread, "question": question, "mode": mode,
                    "mode_set_by": mode_set_by, "controller": controller, "phase": "open",
                    "budget": {"per_party_messages": 3, "deadline_ms": now + 10 * MINUTE, "rounds": 2},
                    "quota_used": {}, "standing": [], "vetoes": 0, "mode_changes": 0}
        tx.execute("INSERT INTO decisions(id, thread, question, mode, mode_set_by, controller, per_party_messages, rounds, "
                   "deadline_ms, opened_ms, updated_ms) VALUES (?, ?, ?, ?, ?, ?, 3, 2, ?, ?, ?)",
                   (decision["id"], thread, question, mode, mode_set_by, controller, now + 10 * MINUTE, now, now))
        append(tx, space=space, type="decision.opened", actor="hub", data=decision, thread=thread)
        self.opened.append(decision)
        return decision

    def _emit(self, thread: str, type: str, data: dict) -> None:
        with transaction(self.db) as tx:
            space = tx.execute("SELECT space FROM threads WHERE id = ?", (thread,)).fetchone()[0]
            append(tx, space=space, type=type, actor="hub", data=data, thread=thread)

    def decision_of(self, thread: str) -> dict:
        return next(d for d in self.opened if d["thread"] == thread)

    def escalate(self, thread: str) -> None:
        self._emit(thread, "decision.escalated", {**self.decision_of(thread), "phase": "escalated"})

    def phase(self, thread: str, type: str, phase: str) -> None:
        self._emit(thread, type, {**self.decision_of(thread), "phase": phase})

    def record(self, thread: str, plan: List[tuple], decided_by: str = "controller") -> dict:
        made = {"id": new_id("r_"), "decision": self.decision_of(thread)["id"], "decided_by": decided_by,
                "provisional": decided_by == "rule", "at_ms": now_ms(),
                "plan": [{"step": i + 1, "agent": agent, "does": does, "refs": [f"{FILE}#refund"]}
                         for i, (agent, does) in enumerate(plan)], "steps_done": []}
        self._emit(thread, "decision.made", made)
        return made

    def step_done(self, thread: str, made: dict, step: int) -> dict:
        made = {**made, "steps_done": made["steps_done"] + [step]}
        self._emit(thread, "decision.step_done", made)
        return made


def logged(db, *types: str) -> List[dict]:
    with transaction(db, write=False) as tx:
        rows = tx.execute("SELECT type, actor, thread, data FROM events ORDER BY id").fetchall()
    return [{"type": t, "actor": a, "thread": th, "data": json.loads(d)} for t, a, th, d in rows
            if not types or t in types]


class Space:
    def __init__(self, agents=(CODEX, CLAUDE, THIRD)):
        self._folder = tempfile.TemporaryDirectory()
        self.db = open_db(os.path.join(self._folder.name, "hub.sqlite3"))
        self.board = FakeBoard()
        self.db.board = Board(self.board.url, self.board.token)
        self.callers = {a: Caller(a, a.split("/")[0], "agent", SPACE) for a in agents}
        with transaction(self.db) as tx:
            for agent in agents:
                register_agent(tx, {"agent": agent, "owner": agent.split("/")[0], "space": SPACE,
                                    "kind": "local_harness"}, "agent")
                record_signal(tx, agent, "session_start")
        self.decisions = FakeDecisions(self.db)
        self._patch = mock.patch("hub.decisions.open_decision", self.decisions.open_decision)
        self._patch.start()

    def close(self) -> None:
        self._patch.stop()
        self.board.close()
        self._folder.cleanup()

    def touch(self, agent: str, kind: str = "signature", symbol: str = "refund", file: str = FILE,
              denied: Optional[str] = None, base_hash: str = "h0") -> dict:
        body = {"file": file, "symbol": symbol, "kind": kind, "base_hash": base_hash}
        if denied is not None:
            body["denied"] = denied
        with transaction(self.db) as tx:
            return conflicts.record_touch(tx, self.callers[agent], body)

    def hold(self, agent: str) -> dict:
        with transaction(self.db, write=False) as tx:
            return {**conflicts.hold_state(tx, self.callers[agent]), "fetched_ms": now_ms()}

    def allowed(self, symbol: str = "refund") -> Optional[str]:
        return next((h["allowed"] for h in self.hold(CODEX)["holds"] if h["symbol"] == symbol), None)

    def tick(self) -> None:
        conflicts.tick(self.db)

    def signal(self, agent: str, signal: str) -> None:
        with transaction(self.db) as tx:
            record_signal(tx, agent, signal)

    def events(self, *types: str) -> List[dict]:
        return logged(self.db, *types)

    def states(self) -> List[str]:
        return [e["data"]["state"] for e in self.events("coding.conflict_opened", "coding.conflict_state")]

    def rows(self, sql: str, *args) -> list:
        with transaction(self.db, write=False) as tx:
            return [tuple(r) for r in tx.execute(sql, args)]


class ConflictsTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.clock = stack.enter_context(fake_clock())
        self.space = Space()
        stack.callback(lambda: self.space.close())

    def conflict(self) -> dict:
        self.space.touch(CODEX)
        self.space.touch(CLAUDE, denied="held")
        return self.space.events("coding.conflict_opened")[0]

    def test_first_signature_touch_makes_its_agent_the_one_allowed(self):
        hold = self.space.touch(CODEX)
        self.assertEqual([(h["symbol"], h["allowed"], h["conflict"]) for h in hold["holds"]], [("refund", CODEX, None)])
        self.assertEqual([e["data"] for e in self.space.events("coding.touch")],
                         [{"agent": CODEX, "file": FILE, "symbol": "refund", "kind": "signature"}])
        self.assertEqual(self.space.events("coding.conflict_opened"), [])

    def test_denied_edit_records_no_touch_and_opens_one_conflict_with_frozen_parties(self):
        self.space.touch(CODEX)
        hold = self.space.touch(CLAUDE, denied="Pastor held this edit.")
        self.space.touch(CLAUDE, denied="Pastor held this edit.")
        self.assertEqual([e["data"] for e in self.space.events("coding.edit_denied")],
                         [{"agent": CLAUDE, "file": FILE, "symbol": "refund", "reason": "Pastor held this edit."}] * 2)
        self.assertEqual(self.space.rows("SELECT agent FROM touches"), [(CODEX,)])
        opened = self.space.events("coding.conflict_opened")
        self.assertEqual(len(opened), 1)
        self.assertEqual({k: opened[0]["data"][k] for k in ("symbol", "severity", "first", "second", "state")},
                         {"symbol": f"{FILE}#refund", "severity": "breaking", "first": CODEX, "second": CLAUDE,
                          "state": "detected"})
        self.assertEqual(self.space.states(), ["detected", "negotiating"])
        entry = hold["holds"][0]
        self.assertEqual((entry["allowed"], entry["conflict"], entry["thread"], entry["state"]),
                         (CODEX, opened[0]["data"]["conflict"], opened[0]["thread"], "negotiating"))
        with self.assertRaises(Exception):
            with transaction(self.space.db) as tx:
                tx.execute("UPDATE conflicts SET first_party = ?", (CLAUDE,))

    def test_conflict_opens_a_coding_thread_and_a_first_come_decision_led_by_the_first_mover(self):
        opened = self.conflict()
        thread = self.space.events("thread.opened")[0]
        self.assertEqual((thread["data"]["app"], [p["agent"] for p in thread["data"]["participants"]]),
                         ("coding.conflict", [CODEX, CLAUDE]))
        self.assertEqual(thread["data"]["id"], opened["thread"])
        decision = self.space.decisions.decision_of(opened["thread"])
        self.assertEqual((decision["mode"], decision["controller"]), ("first_come", CODEX))

    def test_a_breaking_touch_that_got_through_still_opens_the_conflict(self):
        self.space.touch(CODEX)
        self.space.touch(CLAUDE, base_hash="h1")
        self.assertEqual(self.space.events("coding.edit_denied"), [])
        self.assertEqual([e["data"]["second"] for e in self.space.events("coding.conflict_opened")], [CLAUDE])

    def test_body_and_whole_file_touches_never_make_a_mover(self):
        self.space.touch(CODEX, kind="body")
        self.space.touch(CODEX, kind="delete_or_rename", symbol="", file="README.md")
        self.space.touch(CLAUDE, kind="signature")
        self.assertEqual(self.space.events("coding.conflict_opened"), [])
        self.assertEqual(self.space.allowed(), CLAUDE)

    def test_first_mover_lapses_fifteen_minutes_after_its_last_change(self):
        self.space.touch(CODEX)
        self.clock.advance(10 * MINUTE)
        self.space.touch(CODEX, base_hash="h1")
        self.clock.advance(14 * MINUTE)
        self.assertEqual(self.space.allowed(), CODEX)
        self.clock.advance(MINUTE)
        self.assertIsNone(self.space.allowed())

    def test_a_third_agent_joins_the_open_conflict_as_observer_and_waits(self):
        opened = self.conflict()
        self.space.touch(THIRD, denied="held")
        self.assertEqual(len(self.space.events("coding.conflict_opened")), 1)
        joined = self.space.events("thread.participant_joined")
        self.assertEqual([(e["thread"], e["data"]) for e in joined], [(opened["thread"], {"agent": THIRD, "role": "observer"})])
        self.assertEqual(self.space.allowed(), CODEX)

    def test_plan_steps_move_the_hold_and_the_last_one_resolves_it(self):
        thread = self.conflict()["thread"]
        made = self.space.decisions.record(thread, [(CODEX, "add reason to refund"), (CLAUDE, "switch callers")])
        self.space.tick()
        self.assertEqual(self.space.states(), ["detected", "negotiating", "decided", "enforced"])
        self.assertEqual(self.space.allowed(), CODEX)
        self.assertEqual(self.space.hold(CLAUDE)["holds"][0]["step"], {"step": 1, "does": "add reason to refund"})
        made = self.space.decisions.step_done(thread, made, 1)
        self.space.tick()
        self.assertEqual(self.space.allowed(), CLAUDE)
        self.space.decisions.step_done(thread, made, 2)
        self.space.tick()
        self.assertEqual(self.space.states()[-1], "resolved")
        self.assertEqual(self.space.hold(CLAUDE)["holds"], [])

    def test_steps_for_agents_outside_the_conflict_do_not_hold_anyone(self):
        thread = self.conflict()["thread"]
        made = self.space.decisions.record(thread, [(THIRD, "update the export"), (CLAUDE, "add the parameter")])
        self.space.tick()
        self.assertEqual(self.space.allowed(), CLAUDE)
        self.space.decisions.step_done(thread, made, 2)
        self.space.tick()
        self.assertEqual(self.space.states()[-1], "resolved")

    def test_escalation_then_owners_or_rule_decide(self):
        for decided_by in ("owners", "rule"):
            with self.subTest(decided_by=decided_by):
                self.space.close()
                self.space = Space()
                thread = self.conflict()["thread"]
                self.space.decisions.escalate(thread)
                self.space.tick()
                self.assertEqual(self.space.states()[-1], "escalated")
                self.assertEqual(self.space.allowed(), CODEX)
                self.space.decisions.record(thread, [(CODEX, "keep the new signature")], decided_by=decided_by)
                self.space.tick()
                self.assertEqual(self.space.states()[2:], ["escalated", "decided", "enforced"])

    def test_hold_cap_ends_the_hold_and_old_touches_never_rearm_it(self):
        self.conflict()
        self.clock.advance(60 * MINUTE - 1)
        self.assertEqual(self.space.allowed(), CODEX)
        self.clock.advance(1)
        self.assertIsNone(self.space.allowed())
        self.space.tick()
        self.assertEqual(self.space.states()[-1], "stale")
        self.clock.advance(1000)
        self.space.touch(CLAUDE, base_hash="h2")
        self.assertEqual(len(self.space.events("coding.conflict_opened")), 1)
        self.assertEqual(self.space.allowed(), CLAUDE)

    def test_a_party_whose_session_ends_expires_the_conflict(self):
        self.conflict()
        self.space.tick()
        self.assertEqual(self.space.allowed(), CODEX)
        self.space.signal(CLAUDE, "session_end")
        self.space.tick()
        self.assertEqual(self.space.states()[-1], "expired")
        self.assertIsNone(self.space.allowed())

    def test_a_repeated_touch_is_recorded_once(self):
        self.space.touch(CODEX)
        self.space.touch(CODEX)
        self.assertEqual(len(self.space.events("coding.touch")), 1)

    def test_tick_twice_changes_nothing_more(self):
        thread = self.conflict()["thread"]
        self.space.decisions.record(thread, [(CODEX, "add reason")])
        self.space.tick()
        before = len(self.space.events())
        self.space.tick()
        self.assertEqual(len(self.space.events()), before)


if __name__ == "__main__":
    unittest.main()
