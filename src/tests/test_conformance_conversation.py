import itertools
import json
import os
import random
import tempfile
import unittest
from collections import deque
from unittest import mock

from hub import decisions, delivery, network, registry
from hub.db import open_db, transaction
from hub.decisions import rules
from contract.platform import PastorError, fake_clock, now_ms
from tests.models import checker, conv
from tests.support import with_board

DEPTH = 12
WALKS = int(os.environ.get("PASTOR_CONFORMANCE_WALKS", "120"))
WALK_STEPS = 40
REAL_MODE = {"peers": "peers", "debate": "debate", "fcfs": "first_come", "pareto": "pareto"}
MODEL_MODE = {real: model for model, real in REAL_MODE.items()}
POLICY = {"PASTOR_DECISION_QUOTA": str(conv.B), "PASTOR_DEBATE_ROUNDS": str(conv.R), "PASTOR_DECISION_DEADLINE_S": "600",
          "PASTOR_VETO_WINDOW_S": "10", "PASTOR_OWNER_SILENCE_S": "1800", "PASTOR_LOG": "off"}
PARTY_PROBES = (("share_context", "ShareContext"), ("propose", "Propose"), ("accept", "Accept"),
                ("escalate", "PartyEscalates"), ("argue", "ArguePosition"), ("concede", "Concede"),
                ("suggest", "Suggest"), ("adopt", "ControllerAdoptsSuggestion"),
                ("reject", "ControllerRejectsSuggestion"), ("decide", "ControllerDecides"))
OWNER_PROBES = (("decide", "OwnersDecide"), ("veto", "OwnerVetoes"), ("reopen", "OwnerReopens"))
REFUSED = ("act_not_allowed", "invalid_state", "forbidden")
PUTS_A_PLAN = ("propose", "argue", "suggest")


def replayable(next_states):
    return lambda s: [(a, t) for a, t in next_states(s) if not a.startswith("ScoresNameALeader")]


def model(modes=("peers", "debate", "fcfs", "pareto")):
    m = conv.model(list(modes))
    return {**m, "next": replayable(m["next"])}


def shortest_paths():
    m = model()
    parent = {s: None for s in m["init"]}
    depth = {s: 0 for s in m["init"]}
    queue, ends = deque(m["init"]), {}
    while queue:
        s = queue.popleft()
        if depth[s] >= DEPTH:
            continue
        for a, t in m["next"](s):
            ends.setdefault((s.mode, s.phase, a, t.phase, s.grok), (s, a, t))
            if t not in depth:
                depth[t], parent[t] = depth[s] + 1, (s, a)
                queue.append(t)
    paths = []
    for s, a, t in ends.values():
        steps, x = [(a, t)], s
        while parent[x] is not None:
            prev, pa = parent[x]
            steps.append((pa, x))
            x = prev
        paths.append([("Init", x)] + list(reversed(steps)))
    return paths


def act_is(name, **want):
    def pred(s, a, t):
        return conv.act_parts(a)[0] == name and all(getattr(t, k) == v for k, v in want.items())
    return pred


SCENARIOS = {
    "peers agree: every party accepts one proposal": ("peers", [act_is("Accept", phase="agreed")]),
    "peers time out and escalate to owners": ("peers", [act_is("DeadlinePasses", phase="escalated")]),
    "a peer goes offline and the conversation times out": ("peers", [act_is("DeadlinePasses", phase="timed_out")]),
    "debate deadlock: rounds run out, escalates, owners decide": ("debate", [act_is("RoundsExhausted"), act_is("OwnersDecide")]),
    "debate ends by concession": ("debate", [act_is("Concede", phase="agreed")]),
    "first-come suggestion rejected, then controller decides": (
        "fcfs", [act_is("ControllerRejectsSuggestion"), act_is("ControllerDecides")]),
    "first-come suggestion adopted": ("fcfs", [act_is("ControllerAdoptsSuggestion")]),
    "owner vetoes, reopens, and a new decision is recorded": (
        "peers", [act_is("OwnerVetoes"), act_is("OwnerReopens"), act_is("RecordWrittenReportsSent")]),
    "owner vetoes and the conversation closes as vetoed": ("peers", [act_is("OwnerVetoes"), act_is("CloseAsVetoed")]),
    "Grok joins as a party and must accept too": (
        "peers", [act_is("GrokJoinsAsParty"), lambda s, a, t: a == "Accept:G" and t.phase == "agreed"]),
    "Grok joins a debate as a full party and wins it": (
        "debate", [lambda s, a, t: t.decider == "G" and t.decided_by == "agents"]),
    "three-way debate: one concedes, debate goes on, then a winner": (
        "debate", [lambda s, a, t: a.startswith("Concede") and len(t.parties) == 3 and t.phase == "proposing",
                   act_is("Concede", phase="agreed")]),
    "Grok joins as a party in first-come and suggests": ("fcfs", [lambda s, a, t: a == "Suggest:G"]),
    "Grok joins as observer in first-come mode": ("fcfs", [act_is("GrokJoinsAsObserver")]),
    "mode changed mid-conversation from peers to debate": ("peers", [act_is("AllPartiesAgreeToChangeMode", mode="debate")]),
    "pareto scores unavailable, falls back to peers": ("pareto", [act_is("ScoresUnavailable")]),
    "owners silent, rule decides provisionally": ("peers", [act_is("OwnersSilentRuleDecides")]),
    "Grok joins mid-decision with every party's consent": ("peers", [act_is("AllPartiesAgreeToAddGrokAsParty")]),
    "a party that proposed in peers wins the debate it switched to without arguing again": (
        "peers", [act_is("Propose"), act_is("AllPartiesAgreeToChangeMode", mode="debate"), act_is("Concede", phase="agreed")]),
}


class Walk:
    def __init__(self, test, db, clock, n, mode):
        self.test, self.db, self.clock = test, db, clock
        self.ids = {"A": f"jesus/codex#a{n}", "B": f"jan/claude-code#b{n}", "G": f"jesus/grok{n}"}
        self.letters = {real: letter for letter, real in self.ids.items()}
        self.ids_used = itertools.count()
        space = self.space = f"github.com/conformance/walk{n}"
        with transaction(db) as tx:
            for letter, (owner, kind) in {"A": ("jesus", "local_harness"), "B": ("jan", "local_harness"),
                                          "G": ("jesus", "hosted_agent")}.items():
                card = {"agent": self.ids[letter], "owner": owner, "space": space, "kind": kind}
                if kind == "hosted_agent":
                    card["reach"] = {"inbound": ["webhook"], "outbound": ["mcp_remote"], "typical_reply_s": 60}
                network.found(tx, owner)
                registry.register_agent(tx, card, "hosted" if kind == "hosted_agent" else "agent")
                registry.record_signal(tx, self.ids[letter], "webhook_healthy" if letter == "G" else "session_start")
            self.thread = delivery.open_thread(tx, space=space, app="discuss", topic="How do refund() changes land?",
                                              opened_by=self.ids["A"], parties=[self.ids["A"], self.ids["B"]])["id"]
            self.decision = decisions.open_decision(tx, thread=self.thread, space=space,
                                                    question="How do refund() changes land?",
                                                    mode=REAL_MODE[mode])["id"]
        self.callers = {letter: registry.Caller(real, real.split("/")[0], "hosted" if letter == "G" else "agent", space)
                        for letter, real in self.ids.items()}

    def letter(self, real):
        return self.letters[real] if real else None

    def stored(self, tx):
        row = tx.execute("SELECT * FROM decisions WHERE id = ?", (self.decision,)).fetchone()
        return rules.from_row(row, json.loads(row["quota_used"]), json.loads(row["standing"]), json.loads(row["state"]))

    def real(self, scores=None):
        with transaction(self.db, write=False) as tx:
            d = self.stored(tx)
            members = delivery.participants(tx, self.thread)
            parties = [m["agent"] for m in members if m["role"] == "party"]
            present = [p for p in parties if registry.presence_of(tx, p) != registry.OFFLINE]
            recorded = tx.execute("SELECT count(*) FROM decision_records WHERE decision = ?", (self.decision,)).fetchone()[0]
        self.test.assertLessEqual(recorded, 1, "a decision has at most one record")
        letters = lambda agents: frozenset(self.letter(a) for a in agents)
        phase = rules.wire_phase(d.phase)
        o = d.outcome
        if o is None or o.decided_by in ("owners", "rule"):
            decider = o and o.decided_by
        else:
            decider = self.letter(o.decider) or "all"
        outcome = {"record": "agreed", "vetoed": "vetoed"}.get(d.closed_as) or ("timed_out" if d.phase == rules.TIMED_OUT else None)
        grok = next((m["role"] for m in members if m["agent"] == self.ids["G"]), "out")
        return conv.S(
            phase="proposing" if phase == "resolving" else phase, mode=MODEL_MODE[d.mode], parties=letters(parties),
            present=letters(present), ctx=letters(d.ctx), prop=self.letter(d.proposal.by) if d.proposal else None,
            acc=letters(d.accepted), msgs=frozenset((self.letter(p), n) for p, n in d.quota_used.items() if n), rnd=d.rnd,
            argued=letters(d.argued), sugg=d.suggestion_state, scores=scores,
            decided_by={"parties": "agents", "owners": "owner"}.get(o.decided_by, o.decided_by) if o else None,
            decider=decider, mode_changes=d.mode_changes, vetoes=d.reopens, outcome=outcome, enforced=recorded == 1,
            grok=grok, standing=letters(d.standing), spoke=letters(d.spoke))

    def phase(self):
        with transaction(self.db, write=False) as tx:
            return self.stored(tx)

    def act(self, letter, name, **extra):
        envelope = {"id": f"01W{self.decision[-12:]}{next(self.ids_used):06d}", "from": self.ids[letter],
                    "to": [{"kind": "thread", "id": self.thread}], "act": name, "text": f"{letter} {name}",
                    "thread": self.thread, **extra}
        if name in PUTS_A_PLAN:
            envelope["data"] = [{"schema": "plan@1", "value": {"steps": [
                {"step": 1, "agent": self.ids[letter], "does": f"{letter}'s change to refund()", "refs": ["src/payments.py#refund"]}]}}]
        with transaction(self.db) as tx:
            return decisions.act(tx, self.callers[letter], envelope)

    def owner(self, choice):
        with transaction(self.db) as tx:
            return decisions.owner_choice(tx, owner="jesus", decision=self.decision, space=self.space, choice=choice)

    def join(self, role, consenting=()):
        with transaction(self.db) as tx:
            decisions.join(tx, thread=self.thread, space=self.space, agent=self.ids["G"], role=role,
                           consenting=[self.ids[p] for p in consenting])

    def signal(self, letter, online):
        hosted = letter == "G"
        signal = ("webhook_healthy" if hosted else "session_start") if online else ("webhook_fails_3x" if hosted else "session_end")
        with transaction(self.db) as tx:
            registry.record_signal(tx, self.ids[letter], signal)

    def tick(self, until=None):
        if until is not None and until > now_ms():
            self.clock.advance(until - now_ms())
        decisions.tick(self.db)

    def apply(self, s, a, t):
        name, who = conv.act_parts(a)
        d = self.phase()
        silence, window = int(POLICY["PASTOR_OWNER_SILENCE_S"]) * 1000, int(POLICY["PASTOR_VETO_WINDOW_S"]) * 1000
        party_acts = {"ShareContext": "share_context", "Propose": "propose", "PartyEscalates": "escalate",
                      "ArguePosition": "argue", "Concede": "concede", "Suggest": "suggest",
                      "ControllerAdoptsSuggestion": "adopt", "ControllerRejectsSuggestion": "reject",
                      "ControllerDecides": "decide"}
        if name in ("PeerGoesOffline", "PeerComesBack"):
            self.signal(who, online=name == "PeerComesBack")
        elif name in party_acts:
            self.act(who, party_acts[name])
        elif name == "Accept":
            self.act(who, "accept", in_reply_to=d.proposal.message)
        elif name == "GrokJoinsAsObserver":
            self.join("observer")
        elif name == "GrokJoinsAsParty":
            self.join("party")
        elif name == "AllPartiesAgreeToAddGrokAsParty":
            self.join("party", consenting=sorted(s.parties))
        elif name == "AllPartiesAgreeToChangeMode":
            for party in sorted(s.parties):
                self.act(party, "change_mode", data=[{"schema": "mode@1", "value": {"mode": REAL_MODE[t.mode]}}])
        elif name in ("OwnersDecide", "OwnerVetoes"):
            self.owner("decide" if name == "OwnersDecide" else "veto")
        elif name == "OwnerReopens":
            self.owner("reopen")
            self.test.assertEqual(rules.wire_phase(self.phase().phase), "context", "a reopen returns to context exchange")
            for party in sorted(t.ctx):
                self.act(party, "share_context")
        elif name == "DeadlinePasses":
            self.tick(until=d.deadline_ms)
        elif name == "OwnersSilentRuleDecides":
            self.tick(until=d.escalated_ms + silence)
        elif name == "RecordWrittenReportsSent":
            self.tick(until=d.agreed_ms + window)
        elif name == "CloseAsVetoed":
            self.tick(until=None if d.vetoes > 1 else d.vetoed_ms + silence)
        elif name in ("RoundsExhausted", "ScoresUnavailable", "ScoresTie"):
            self.tick()
        else:
            raise AssertionError(f"no mapping for the model action {a}")

    def refuses(self, what, attempt):
        with self.test.assertRaises(PastorError, msg=f"the hub accepted {what}, which the model forbids here") as raised:
            attempt()
        self.test.assertIn(raised.exception.code, REFUSED, raised.exception.message)

    def probe(self, s):
        offered = {a for a, _ in conv.nxt(s)}
        d, before = self.phase(), self.real(scores=s.scores)
        for party in sorted(s.parties & s.present):
            for name, kind in PARTY_PROBES:
                if f"{kind}:{party}" not in offered:
                    extra = {"in_reply_to": d.proposal.message} if name == "accept" and d.proposal else {}
                    self.refuses(f"{name} by {party}", lambda: self.act(party, name, **extra))
        for choice, kind in OWNER_PROBES:
            if f"{kind}:owners" not in offered:
                self.refuses(f"an owner's {choice}", lambda: self.owner(choice))
        if s.grok == "observer":
            self.refuses("share_context by the observer G", lambda: self.act("G", "share_context"))
        self.test.assertEqual(self.real(scores=s.scores), before, "refused acts change nothing")

    def drain(self):
        silence, window = int(POLICY["PASTOR_OWNER_SILENCE_S"]) * 1000, int(POLICY["PASTOR_VETO_WINDOW_S"]) * 1000
        for _ in range(8):
            d = self.phase()
            if d.phase in (rules.CLOSED, rules.TIMED_OUT):
                with transaction(self.db, write=False) as tx:
                    made = tx.execute("SELECT count(*) FROM events WHERE type = 'decision.made' AND thread = ?",
                                      (self.thread,)).fetchone()[0]
                self.test.assertLessEqual(made, 1, "a decision is recorded once")
                return
            self.tick(until=max(d.deadline_ms, now_ms() + silence + window))
        self.test.fail(f"the decision is still {self.phase().phase} after the hub's clock ran out every budget")


class ReplayCase(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, POLICY)
        self.env.start()
        self.folder = tempfile.TemporaryDirectory()
        self.db = open_db(os.path.join(self.folder.name, "hub.sqlite3"))
        with_board(self, self.db)
        self.clock_context = fake_clock(1_795_238_900_000)
        self.clock = self.clock_context.__enter__()
        self.walks = itertools.count()

    def tearDown(self):
        self.clock_context.__exit__(None, None, None)
        self.folder.cleanup()
        self.env.stop()

    def replay(self, path):
        (_, s), steps = path[0], path[1:]
        walk = Walk(self, self.db, self.clock, next(self.walks), s.mode)
        self.assertEqual(walk.real(scores=s.scores), s, "the decision opens as the model starts")
        before = walk.real(scores=s.scores)
        for a, t in steps:
            try:
                walk.apply(s, a, t)
            except PastorError as exc:
                self.fail(f"the hub refused {a}, which the model allows: {exc.code}: {exc.message}\n{trace(path, a)}")
            after = walk.real(scores=t.scores)
            self.assertEqual(diff(after, t), {}, f"after {a} the stored decision differs from the model\n{trace(path, a)}")
            for rule, (sentence, holds) in conv.INVARIANTS.items():
                self.assertTrue(holds(after), f"{rule} breaks on the stored decision after {a}: {sentence}\n{trace(path, a)}")
            for rule, (sentence, holds) in conv.STEPS.items():
                self.assertTrue(holds(before, a, after), f"{rule} breaks on the step {a}: {sentence}\n{trace(path, a)}")
            s, before = t, after
        walk.probe(s)
        walk.drain()


class ConversationConformanceTest(ReplayCase):
    def test_named_scenarios_from_statecharts_md(self):
        for name, (mode, preds) in SCENARIOS.items():
            with self.subTest(scenario=name):
                path = checker.witness_seq(model([mode]), preds)
                self.assertIsNotNone(path, f"the model no longer reaches: {name}")
                self.replay(path)

    def test_every_transition_within_twelve_steps_along_its_shortest_path(self):
        paths = shortest_paths()
        self.assertGreater(len(paths), 500)
        for path in paths:
            self.replay(path)

    def test_seeded_random_walks(self):
        seed = int(os.environ.get("PASTOR_CONFORMANCE_SEED") or random.randrange(2 ** 32))
        print(f"\nconversation conformance: {WALKS} random walks, seed {seed} (PASTOR_CONFORMANCE_SEED={seed} repeats them)")
        rng, m = random.Random(seed), model()
        for _ in range(WALKS):
            s = rng.choice(m["init"])
            path = [("Init", s)]
            for _ in range(WALK_STEPS):
                options = m["next"](s)
                if not options:
                    break
                a, s = rng.choice(options)
                path.append((a, s))
            with self.subTest(seed=seed, walk=[a for a, _ in path[1:]]):
                self.replay(path)


class PlantedMutationsTest(ReplayCase):
    def assertReplayFails(self, mode, preds):
        path = checker.witness_seq(model([mode]), preds)
        self.assertIsNotNone(path)
        with self.assertRaises(AssertionError) as failed:
            self.replay(path)
        return str(failed.exception)

    def test_accept_without_every_party_fails(self):
        with mock.patch.object(rules, "everyone_accepted", lambda accepted, parties: len(accepted) >= 2):
            why = self.assertReplayFails("peers", [act_is("GrokJoinsAsParty"),
                                                   lambda s, a, t: a.startswith("Accept") and len(t.acc) == 2])
        self.assertIn("Accept", why)

    def test_controller_deciding_with_a_pending_suggestion_fails(self):
        with mock.patch.object(rules, "suggestion_answered", lambda d: True):
            why = self.assertReplayFails("fcfs", [act_is("Suggest")])
        self.assertIn("decide", why)

    def test_reopen_skipping_context_fails(self):
        reopen = rules.reopen

        def straight_back_to_resolving(d, facts):
            return reopen(d, facts)._replace(phase=rules.RESOLVING[d.mode], ctx=d.ctx)

        with mock.patch.object(rules, "reopen", straight_back_to_resolving):
            why = self.assertReplayFails("peers", [act_is("OwnerReopens")])
        self.assertIn("context", why)


def diff(real, expected):
    return {field: (getattr(real, field), getattr(expected, field))
            for field in conv.S._fields if getattr(real, field) != getattr(expected, field)}


def trace(path, last):
    lines = [f"  {i}. {a} -> {conv.show(s)}" for i, (a, s) in enumerate(path)]
    return "model path:\n" + "\n".join(lines) + f"\n  (failed at {last})"


if __name__ == "__main__":
    unittest.main()
