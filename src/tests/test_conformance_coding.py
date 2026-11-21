import os
import shutil
import tempfile
import unittest
from collections import deque
from typing import Callable, Dict
from unittest import mock

from pastor.hub import threads
from pastor.hub.db import transaction
from pastor.local import guard
from pastor.local.guard.symbols import BREAKING, Edit
from pastor.platform import fake_clock
from tests.models import app
from tests.test_conflicts import CLAUDE, CODEX, FILE, MINUTE, SPACE, Space

AGENTS = {"X": CODEX, "Y": CLAUDE}
SIGNATURE = Edit(FILE, "refund", "signature", "h0")
AGE_MS = 60 * MINUTE // app.H


class World:
    def __init__(self, clock):
        self.clock = clock
        self.space = Space(agents=tuple(AGENTS.values()))
        self.threads: Dict[str, str] = {}
        self.record = None
        self._saves = tempfile.TemporaryDirectory()
        self._count = 0

    def close(self) -> None:
        self.space.close()
        self._saves.cleanup()

    def save(self):
        self._count += 1
        path = os.path.join(self._saves.name, f"{self._count}.sqlite3")
        shutil.copyfile(self.space.db.path, path)
        return path, self.clock.ms, dict(self.threads), self.record, list(self.space.decisions.opened)

    def load(self, saved) -> None:
        path, self.clock.ms, threads_, self.record, opened = saved
        for extra in ("-wal", "-shm"):
            if os.path.exists(self.space.db.path + extra):
                os.remove(self.space.db.path + extra)
        shutil.copyfile(path, self.space.db.path)
        self.threads, self.space.decisions.opened = dict(threads_), list(opened)

    def drop(self, saved) -> None:
        os.remove(saved[0])

    def thread(self, s) -> str:
        return self.threads["owner" if s.trigger == "owner" else "auto"]

    def denies(self, t, verdict) -> Dict[str, bool]:
        out = {}
        for name, agent in AGENTS.items():
            cache = self.space.hold(agent) if getattr(t, "d" + name.lower()) == "up" else None
            out[name] = verdict(SIGNATURE, cache).decision == guard.DENY
        return out

    def end_state(self):
        rows = self.space.rows("SELECT state FROM conflicts")
        return rows[0][0] if rows else None


def second_mover(w: World, s, t) -> None:
    w.space.touch(CODEX)
    if t.dy == "up":
        held = guard.verdict(SIGNATURE, w.space.hold(CLAUDE))
        w.space.touch(CLAUDE, denied=held.reason) if held.decision == guard.DENY else w.space.touch(CLAUDE, base_hash="h1")
    else:
        w.space.touch(CLAUDE, base_hash="h1")
    w.threads["auto"] = w.space.events("coding.conflict_opened")[0]["thread"]


def owner_talk(w: World, s, t) -> None:
    with transaction(w.space.db) as tx:
        thread = threads.open_thread(tx, space=SPACE, app="discuss", topic="refund API", opened_by=CODEX,
                                     parties=[CODEX, CLAUDE])
        w.space.decisions.open_decision(tx, thread=thread["id"], question="Which refund API?")
    w.threads["owner"] = thread["id"]


def decision_phase(type: str, phase: str) -> Callable:
    def act(w: World, s, t) -> None:
        w.space.decisions.phase(w.thread(s), type, phase)
    return act


def escalate(w: World, s, t) -> None:
    w.space.decisions.escalate(w.thread(s))
    w.space.tick()


def veto(w: World, s, t) -> None:
    w.space.decisions.phase(w.thread(s), "decision.vetoed", "vetoed")
    w.space.decisions.phase(w.thread(s), "decision.reopened", "context")


def record(w: World, s, t) -> None:
    plan = [(AGENTS[who], f"step {i + 1}") for i, who in enumerate(t.plan or ())]
    w.record = w.space.decisions.record(w.thread(s), plan)
    w.space.tick()


def step_done(w: World, s, t) -> None:
    w.record = w.space.decisions.step_done(w.thread(s), w.record, s.step + 1)
    w.space.tick()


def nothing(w: World, s, t) -> None:
    pass


ACTIONS: Dict[str, Callable] = {
    "DaemonCrashes": nothing,
    "SupervisorRestartsDaemon": nothing,
    "SecondMoverTriesSameSignatureEditDeniedAndConflictOpens": second_mover,
    "OwnerSaysGoDiscussWithJansAgent": owner_talk,
    "TimePasses": lambda w, s, t: w.clock.advance(AGE_MS),
    "HoldCapReachedBothOwnersNotified": lambda w, s, t: w.space.tick(),
    "BothAgentsNotifiedNegotiatorsStart": nothing,
    "PeerSessionEnds": lambda w, s, t: w.space.signal(CLAUDE, "session_end"),
    "ConflictExpiresPeerGone": lambda w, s, t: w.space.tick(),
    "NegotiatorsAgreeInMode": decision_phase("decision.act", "agreed"),
    "ModeEndsWithoutAgreement": escalate,
    "OwnersDecide": decision_phase("owner.decision", "agreed"),
    "OwnersSilentRuleFirstMover": decision_phase("decision.act", "agreed"),
    "OwnerVetoesBackToNegotiation": veto,
    "ReportsSentPlanEnforced": record,
    "ReportsSentNothingToEnforce": record,
    "StepAgentCommitsStepDone": step_done,
}


def draft_verdict(edit: Edit, hold) -> guard.Verdict:
    entry = next((h for h in (hold or {}).get("holds", ()) if (h["file"], h["symbol"]) == (edit.file, edit.symbol)), None)
    if entry and entry["state"] in ("negotiating", "decided") and edit.kind in BREAKING:
        return guard.Verdict(guard.DENY, "held", "")
    return guard.Verdict(guard.ALLOW, "", "")


def walk(verdict=guard.verdict, stop_at=None) -> dict:
    broken: dict = {}
    model = app.model()
    with fake_clock() as clock:
        world = World(clock)
        try:
            start = model["init"][0]
            queue, saved, paths = deque([start]), {start: world.save()}, {start: ["Init"]}
            edges = 0
            while queue and stop_at not in broken:
                s = queue.popleft()
                for action, t in model["next"](s):
                    world.load(saved[s])
                    ACTIONS[action](world, s, t)
                    edges += 1
                    path = paths[s] + [action]
                    denies = world.denies(t, verdict)
                    with mock.patch.object(app, "would_deny", lambda state, who: denies[who]):
                        for name, (_, holds) in model["invariants"].items():
                            if not holds(t) and name not in broken:
                                broken[name] = path
                    ends = {u.phase for _, u in model["next"](s) if model["terminal"](u)}
                    if t.trigger == "auto" and model["terminal"](t) and world.end_state() not in ends:
                        broken.setdefault("SameEndState", path + [f"real state {world.end_state()}"])
                    if t not in saved:
                        saved[t], paths[t] = world.save(), path
                        queue.append(t)
                world.drop(saved[s])
        finally:
            world.close()
    return {"broken": broken, "states": len(paths), "edges": edges}


class CodingConformanceTest(unittest.TestCase):
    def test_every_model_edge_keeps_the_seven_rules_on_the_real_hold_state(self):
        result = walk()
        self.assertEqual(sorted(result["broken"]), [],
                         "\n".join(f"{rule}: {' -> '.join(path)}" for rule, path in result["broken"].items()))
        self.assertEqual((result["states"], result["edges"]), (876, 2680))

    def test_the_phase_one_draft_rule_breaks_never_both_blocked(self):
        broken = walk(draft_verdict, stop_at="NeverBothBlocked")["broken"]
        self.assertIn("NeverBothBlocked", broken)


if __name__ == "__main__":
    unittest.main()
