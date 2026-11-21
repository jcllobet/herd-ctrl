import itertools
import json
import os
import random
import tempfile
import unittest
from collections import deque
from unittest import mock

from hub import decisions, delivery, registry, tasks, threads
from hub.db import open_db, transaction
from hub.decisions import rules as decision_rules
from hub.tasks import parts, rules
from contract.platform import PastorError, fake_clock, new_id, now_ms
from tests.models import checker
from tests.models import tasks as tm
from tests.models import tasks_join as jm

DEPTH = 12
WALKS = int(os.environ.get("PASTOR_CONFORMANCE_WALKS", "60"))
WALK_STEPS = 40
POLICY = {"PASTOR_LEASE_S": "3600", "PASTOR_RESERVATION_S": "60", "PASTOR_PART_STUCK_S": "300",
          "PASTOR_OWNER_SILENCE_S": "1800", "PASTOR_DECISION_DEADLINE_S": "600", "PASTOR_VETO_WINDOW_S": "10",
          "PASTOR_DECISION_QUOTA": "3", "PASTOR_DEBATE_ROUNDS": "2", "PASTOR_LOG": "off"}
OWNER = {"J": "jesus", "N": "jan"}
LETTER_OF_OWNER = {name: letter for letter, name in OWNER.items()}
REFUSED = ("part_claimed", "reserved", "invalid_state", "forbidden", "claim_lost")
WINDOW_MS = int(POLICY["PASTOR_VETO_WINDOW_S"]) * 1000
SILENCE_MS = int(POLICY["PASTOR_OWNER_SILENCE_S"]) * 1000


def name(action):
    return action.split(":", 1)[0]


def actor(action):
    return action.split(":", 1)[1]


def eager(model, eager_names, keep):
    nxt = model["next"]

    def close(s):
        while True:
            step = next((t for a, t in nxt(s) if name(a) in eager_names and keep(s, a, t)), None)
            if step is None:
                return s
            s = step

    def next_states(s):
        return [(a, close(t)) for a, t in nxt(s) if name(a) not in eager_names and keep(s, a, t)]

    return {**model, "init": [close(s) for s in model["init"]], "next": next_states, "close": close}


def changed(s, t):
    return [i for i in range(len(s.parts)) if s.parts[i] != t.parts[i]]


def keep_tasks(s, a, t):
    n = name(a)
    if n == "PlanningDeadlinePasses":
        return s.online >= set(tm.AGENTS)
    if n == "PartStuckEscalatedToOwners":
        return tm.needs_met(s, changed(s, t)[0])
    if n == "OwnerVetoesThePlan":
        return not any(p[5] and p[0] not in ("done", "dropped") for p in s.parts)
    return n != "OwnersSilentPolicyDropsPartAndItsDependents"


def keep_join(s, a, t):
    n = name(a)
    if n == "AmendmentTimesOut":
        return not s.online >= s.parties
    if n == "PartyProposesNewPartForGrok":
        return s.online >= s.parties
    if n == "OwnersToldTheAmendmentFailed":
        return s.amend >= 2
    return True


def task_model():
    return eager(tm.model(), {"PlanReportedToOwner", "LastPartSettled", "ResultReportedToOwner"}, keep_tasks)


def join_model():
    return eager(jm.model(), {"AmendmentReportedToOwner", "PartyTriesTheAmendmentAgain", "OwnersToldTheAmendmentFailed",
                              "AllWorkSettled", "ResultReportedToOwner"}, keep_join)


def blockers_kept(s):
    return s._replace(parts=tuple((st, h, l, "none" if f == "blocked" and st in ("open", "claimed") else f, r, x)
                                  for st, h, l, f, r, x in s.parts))


def shortest_paths(model, key):
    parent = {s: None for s in model["init"]}
    depth = {s: 0 for s in model["init"]}
    queue, ends = deque(model["init"]), {}
    while queue:
        s = queue.popleft()
        if depth[s] >= DEPTH:
            continue
        for a, t in model["next"](s):
            ends.setdefault(key(s, a, t), (s, a, t))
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


def random_paths(model, seed, walks):
    rng = random.Random(seed)
    for _ in range(walks):
        s = rng.choice(model["init"])
        path = [("Init", s)]
        for _ in range(WALK_STEPS):
            options = model["next"](s)
            if not options:
                break
            a, s = rng.choice(options)
            path.append((a, s))
        yield path


class Walk:

    model_rules = None
    model = None
    env = {}
    project = staticmethod(lambda s: s)

    def __init__(self, test, db, clock, n, letters):
        self.test, self.db, self.clock = test, db, clock
        os.environ.update(self.env)
        self.space = f"github.com/conformance/tasks{n}"
        self.ids = {"A": f"jesus/codex#a{n}", "B": f"jan/claude-code#b{n}", "G": f"jesus/grok{n}"}
        self.letter = {agent: letter for letter, agent in self.ids.items()}
        self.tokens = {}
        with transaction(db) as tx:
            for owner in OWNER.values():
                registry.register_agent(tx, {"agent": owner, "owner": owner, "kind": "human"}, "owner")
            for letter, (owner, kind) in {"A": ("jesus", "local_harness"), "B": ("jan", "local_harness"),
                                          "G": ("jesus", "hosted_agent")}.items():
                card = {"agent": self.ids[letter], "owner": owner, "space": self.space, "kind": kind}
                if kind == "hosted_agent":
                    card["reach"] = {"inbound": ["webhook"], "outbound": ["mcp_remote"], "typical_reply_s": 60}
                registry.register_agent(tx, card, "hosted" if kind == "hosted_agent" else "agent")
                registry.record_signal(tx, self.ids[letter], "webhook_healthy" if letter == "G" else "session_start")
        self.callers = {letter: registry.Caller(agent, agent.split("/")[0], "hosted" if letter == "G" else "agent",
                                                self.space) for letter, agent in self.ids.items()}
        with transaction(db) as tx:
            names = [self.ids[x] for x in letters if x != "A"]
            self.task = tasks.post_task(tx, self.callers["A"], {"with": names, "goal": f"walk {n}"})["thread"]["id"]

    def call(self, fn, *args):
        with transaction(self.db) as tx:
            return fn(tx, *args)

    def tick(self, until=None):
        if until is not None and until > now_ms():
            self.clock.advance(until - now_ms())
        decisions.tick(self.db)
        tasks.expire_leases(self.db)

    def signal(self, letter, online):
        hosted = letter == "G"
        signal = ("webhook_healthy" if hosted else "session_start") if online else ("webhook_fails_3x" if hosted else "session_end")
        self.call(registry.record_signal, self.ids[letter], signal)

    def decision(self):
        with transaction(self.db, write=False) as tx:
            current = tasks._task(tx, self.task).decision
            row = tx.execute("SELECT * FROM decisions WHERE id = ?", (current,)).fetchone()
            return decision_rules.from_row(row, json.loads(row["quota_used"]), json.loads(row["standing"]),
                                           json.loads(row["state"]))

    def act(self, letter, act, **extra):
        envelope = {"id": new_id(), "from": self.ids[letter], "to": [{"kind": "thread", "id": self.task}], "act": act,
                    "text": f"{letter} {act}", "thread": self.task, **extra}
        return self.call(decisions.act, self.callers[letter], envelope)

    def shared(self):
        d = self.decision()
        for letter in sorted(self.parties()):
            if self.ids[letter] not in d.ctx:
                self.act(letter, "share_context")

    def propose(self, letter, act, value):
        self.shared()
        self.act(letter, act, data=[{"schema": "task_plan@1", "value": value}])

    def accept_all(self):
        d = self.decision()
        for letter in sorted(self.parties()):
            if self.ids[letter] not in d.accepted:
                self.act(letter, "accept", in_reply_to=d.proposal.message)
        self.tick(until=now_ms() + WINDOW_MS)

    def veto(self):
        return self.call(tasks.veto_plan, registry.Caller("jesus", "jesus", "owner", None), self.task)

    def owner_choice(self, part, choice):
        return self.call(tasks._part_choice, registry.Caller("jesus", "jesus", "owner", None), {"part": part, "choice": choice})

    def rows(self):
        with transaction(self.db, write=False) as tx:
            return tasks._rows(tx, self.task)

    def part(self, i):
        return self.rows()[i]

    def claim(self, letter, i):
        got = self.call(tasks.claim, self.callers[letter], self.part(i)["id"])
        self.tokens[(letter, i)] = (got["claim"], got["epoch"])
        return got

    def holder_act(self, letter, i, act):
        claim, epoch = self.tokens[(letter, i)]
        fn = {"renew": tasks.renew, "start": tasks.start, "step_done": tasks.finish, "block": tasks.block,
              "clear": tasks.clear, "release": tasks.release}[act]
        return self.call(fn, self.callers[letter], self.part(i)["id"], claim, epoch)

    def renew_held_by(self, letter):
        for i, row in enumerate(self.rows()):
            if row["status"] in rules.HELD and row["holder"] == self.ids[letter]:
                self.holder_act(letter, i, "renew")

    def events(self, kind):
        with transaction(self.db, write=False) as tx:
            rows = tx.execute("SELECT id, actor, data FROM events WHERE space = ? AND thread = ? AND type = ? ORDER BY id",
                              (self.space, self.task, kind))
            return [(r["id"], r["actor"], json.loads(r["data"])) for r in rows]

    def present(self):
        with transaction(self.db, write=False) as tx:
            return frozenset(x for x, agent in self.ids.items() if registry.presence_of(tx, agent) != registry.OFFLINE)

    def parties(self):
        with transaction(self.db, write=False) as tx:
            return frozenset(self.letter[p["agent"]] for p in threads.participants(tx, self.task) if p["role"] == "party")

    def stage(self):
        with transaction(self.db, write=False) as tx:
            return tasks._task(tx, self.task)

    def reported(self, kind):
        records = {"plan": {d["record"] for _, _, d in self.events("task.plan_reported")},
                   "amendment": {d["record"] for _, _, d in self.events("task.amended") if d["record"]}}
        return [(i, d) for i, _, d in self.events("report.delivered")
                if (d.get("kind") == "result") == (kind == "result") and (kind == "result" or d["record"] in records[kind])]

    def stale(self):
        index = {row["id"]: i for i, row in enumerate(self.rows())}
        later = {(self.letter[d["holder"]], d["id"], d["epoch"]) for _, _, d in self.events("task.part_claimed")}
        out = set()
        with transaction(self.db, write=False) as tx:
            for _, sender, message in self.events("message.sent"):
                value = (message.get("data") or [{}])[0].get("value", {})
                if sender != delivery.HUB or value.get("notice") != "claim_lost":
                    continue
                for to in message["to"]:
                    receipt = tx.execute("SELECT state FROM receipts WHERE message = ? AND recipient = ?",
                                         (message["id"], to["id"])).fetchone()
                    letter = self.letter[to["id"]]
                    if receipt["state"] == "sent" and not any(
                            x == letter and p == value["part"] and e > value["epoch"] for x, p, e in later):
                        out.add((letter, index[value["part"]], message["id"]))
        return out

    def deliver_claim_lost(self, letter, i):
        for x, j, message in self.stale():
            if (x, j) == (letter, i):
                self.call(delivery.mark, self.callers[letter], message, "delivered", "tool_boundary_hook")

    def drain(self):
        step = max(*rules.policy(), int(os.environ["PASTOR_DECISION_DEADLINE_S"]) * 1000) + SILENCE_MS + 1000
        for _ in range(30):
            if self.stage().stage == rules.CLOSED:
                return
            self.tick(until=now_ms() + step)
        self.test.fail(f"task {self.task} is still {self.stage().stage} after the hub's clock ran out every budget")

    def told_before_claims(self):
        with transaction(self.db, write=False) as tx:
            rows = tx.execute("SELECT type, data FROM events WHERE space = ? AND thread = ? ORDER BY id",
                              (self.space, self.task)).fetchall()
            owners = set(tasks._owners(tx, tasks._task(tx, self.task)))
        plans = {json.loads(row["data"])["record"] for row in rows if row["type"] == "task.plan_reported"}
        told, heard, opened, made = set(), {}, set(), None
        for row in rows:
            kind, data = row["type"], json.loads(row["data"])
            if kind == "decision.made":
                made = data["id"]
            elif kind == "report.delivered" and data.get("kind") != "result":
                heard.setdefault(data["record"], set()).add(data["owner"])
                told |= {data["owner"]} if data["record"] in plans else set()
            elif kind == "task.plan_vetoed":
                told = set()
            elif kind == "task.part_opened" and data["id"] not in opened:
                opened.add(data["id"])
                missing = owners - heard.get(made, set())
                self.test.assertFalse(missing, f"part {data['goal']} opened before {sorted(missing)} heard the record "
                                      "that planned it")
            elif kind == "task.part_claimed":
                self.test.assertTrue(told >= owners, f"a part was claimed before {sorted(owners - told)} heard the plan")

class TaskWalk(Walk):
    model_rules = tm
    model = staticmethod(lambda: task_model())
    env = {"PASTOR_LEASE_S": "3600", "PASTOR_DECISION_DEADLINE_S": "600", "PASTOR_PART_STUCK_S": "300"}
    project = staticmethod(blockers_kept)
    PLAN = {"parts": [{"goal": "P0", "done_means": "P0 is done"},
                      {"goal": "P1", "done_means": "P1 is done", "needs": [0]}]}

    def __init__(self, test, db, clock, n):
        super().__init__(test, db, clock, n, "ABG")

    def plan(self):
        left = [i for i, row in enumerate(self.rows()) if row["status"] not in rules.SETTLED] or [0, 1]
        planned = []
        for i in left:
            part = {**self.PLAN["parts"][i], "assignee": self.ids[tm.ASSIGNEE[i]]}
            part["needs"] = [left.index(j) for j in part.get("needs", []) if j in left]
            planned.append(part)
        return {"parts": planned}

    def lease_ms(self):
        return rules.lease_ms(rules.policy(), 60)

    def real(self):
        now = now_ms()
        task, rows, present = self.stage(), self.rows(), self.present()
        if task.stage == rules.CLOSED:
            phase = "closed"
        elif task.stage == rules.WORKING_STAGE:
            phase = "working"
        else:
            phase = "plan_escalated" if decision_rules.wire_phase(self.decision().phase) == "escalated" else "planning"
        with transaction(self.db, write=False) as tx:
            lifted = {r["part"] for r in tx.execute("SELECT part FROM part_needs WHERE task = ? AND lifted = 1", (self.task,))}
        shown = []
        for row in rows:
            status, flag = rules.SHOWN_AS.get(row["status"], (row["status"], "none"))
            holder = row["holder"] if row["status"] in rules.HELD else row["finished_by"]
            lease = "none"
            if row["status"] in rules.HELD:
                renew_by = row["deadline_ms"] - 2 * self.lease_ms() // 3
                lease = "live" if self.letter[holder] in present and now < renew_by else "lapsing"
            shown.append((status, self.letter.get(holder), lease, flag, row["status"] == rules.OPEN and rules.reserved(row, now),
                          row["ordinal"] in lifted and row["status"] != rules.DROPPED))
        plan_told = frozenset(LETTER_OF_OWNER[d["owner"]] for _, d in self.reported("plan")
                              if task.stage != rules.PLANNING and d["record"] == task.record)
        return tm.S(phase, present, tuple(shown) or (tm.P(), tm.P()), plan_told,
                    frozenset(LETTER_OF_OWNER[d["owner"]] for _, d in self.reported("result")), task.vetoed,
                    frozenset((x, i) for x, i, _ in self.stale()))

    def apply(self, s, a, t):
        n, who = name(a), actor(a)
        if n in ("AgentGoesOffline", "AgentComesBack"):
            self.signal(who, n == "AgentComesBack")
            if n == "AgentComesBack":
                self.renew_held_by(who)
        elif n == "ClaimLostDeliveredToStaleHolder":
            (x, i), = s.stale - t.stale
            self.deliver_claim_lost(x, i)
        elif n == "AllPartiesAgreeOnTheSplit":
            self.propose("A", "propose", self.plan())
            self.accept_all()
        elif n == "PlanningDeadlinePasses":
            self.propose("A", "propose", self.plan())
            self.tick(until=self.decision().deadline_ms)
        elif n == "OwnersSettleThePlan":
            self.call(lambda tx: decisions.owner_choice(tx, owner="jesus", decision=self.decision().id, choice="decide"))
            self.tick(until=now_ms() + WINDOW_MS)
        elif n == "OwnersSilentPosterPlansAlone":
            self.tick(until=self.decision().escalated_ms + SILENCE_MS)
            self.tick(until=now_ms() + WINDOW_MS)
        elif n == "OwnerVetoesThePlan":
            self.veto()
        elif n in ("AgentClaimsPart", "AgentTakesBlockedPart"):
            self.claim(who, next(i for i in changed(s, t) if t.parts[i][1] == who))
        else:
            self.apply_part(s, a, t, n, who)

    def apply_part(self, s, a, t, n, who):
        i = changed(s, t)[0] if changed(s, t) else None
        if n.startswith(("OwnersDropThePart", "OwnersSilentPolicyDropsPart", "OwnersUnblockThePart")):
            i = next(k for k in range(len(s.parts)) if s.parts[k][3] == "escalated" and t.parts[k] != s.parts[k])
        row = self.part(i)
        policy = rules.policy()
        if n == "ReservationLapsesAnyoneMayClaim":
            self.tick(until=row["reserved_until_ms"])
        elif n == "HolderMissesARenewal":
            self.clock.advance(max(0, row["deadline_ms"] - 2 * self.lease_ms() // 3 - now_ms()))
        elif n == "LeaseExpiresPartBackToPool":
            self.tick(until=row["deadline_ms"])
        elif n == "PartStuckEscalatedToOwners":
            self.tick(until=row["updated_ms"] + policy.stuck_ms)
        elif n.startswith("OwnersSilentPolicyDropsPart"):
            self.tick(until=row["updated_ms"] + policy.owner_silence_ms)
        elif n == "OwnersUnblockThePart":
            self.owner_choice(row["id"], "unblock")
        elif n.startswith("OwnersDropThePart"):
            self.owner_choice(row["id"], "lift" if "AndLiftTheDependency" in n else "drop")
        elif n == "HolderStartsWork":
            self.holder_act(who, i, "start")
            if t.parts[i][3] == "blocked":
                self.holder_act(who, i, "block")
        else:
            act = {"HolderRenews": "renew", "HolderFinishesPart": "step_done", "HolderHitsABlocker": "block",
                   "HolderClearsTheBlocker": "clear", "HolderReleasesPart": "release"}.get(n)
            if act is None:
                raise AssertionError(f"no mapping for the model action {a}")
            self.holder_act(who, i, act)

    def refused(self, what, attempt):
        with self.test.assertRaises(PastorError, msg=f"the hub accepted {what}, which tasks.py forbids here") as caught:
            attempt()
        self.test.assertIn(caught.exception.code, REFUSED, f"{what}: {caught.exception.message}")

    def probe(self, s):
        offered = tm.nxt(s)
        before = self.real()
        rows = self.rows()
        for i, row in enumerate(rows):
            claims = {actor(a) for a, t in offered if name(a) in ("AgentClaimsPart", "AgentTakesBlockedPart")
                      and t.parts[i][1] == actor(a) and s.parts[i][0] == "open"}
            for x in sorted(s.online - claims):
                self.refused(f"a claim of P{i} by {x}", lambda: self.call(tasks.claim, self.callers[x], row["id"]))
            if row["status"] in rules.HELD:
                for x in sorted(s.online - {self.letter[row["holder"]]}):
                    claim, epoch = self.tokens.get((x, i), ("pt_not_" + x, row["epoch"]))
                    for fn in (tasks.finish, tasks.release, tasks.renew):
                        self.refused(f"{fn.__name__} of P{i} by the non-holder {x}",
                                     lambda: self.call(fn, self.callers[x], row["id"], claim, epoch))
            choices = {name(a) for a, t in offered if changed(s, t) and i in changed(s, t) and s.parts[i][3] == "escalated"}
            allowed = {"unblock": "OwnersUnblockThePart" in choices,
                       "drop": bool({"OwnersDropThePart", "OwnersDropThePartAndItsDependents"} & choices),
                       "lift": bool({"OwnersDropThePart", "OwnersDropThePartAndLiftTheDependency"} & choices)}
            for choice, ok in allowed.items():
                if not ok:
                    self.refused(f"an owner's {choice} of P{i}", lambda: self.owner_choice(row["id"], choice))
        if rows and not any(name(a) == "OwnerVetoesThePlan" for a, _ in offered):
            self.refused("an owner's veto", self.veto)
        self.test.assertEqual(self.real(), before, "refused acts change nothing")


class JoinWalk(Walk):
    model_rules = jm
    model = staticmethod(lambda: join_model())
    env = {"PASTOR_LEASE_S": "120", "PASTOR_DECISION_DEADLINE_S": "3600", "PASTOR_PART_STUCK_S": "1000000"}

    def __init__(self, test, db, clock, n):
        super().__init__(test, db, clock, n, "AB")
        self.propose("A", "propose", {"parts": [{"goal": "P1", "done_means": "P1 is done", "assignee": self.ids["A"]}]})
        self.accept_all()
        self.claim("A", 0)
        self.holder_act("A", 0, "start")
        self.new_part_claimed = False

    def project(self, s):
        return s._replace(p2_reserved=False) if self.new_part_claimed else s

    def amendments(self):
        plan = self.events("task.plan_reported")[0][0]
        acts = self.events("decision.act")
        ended = {d["id"] for kind in ("decision.timed_out", "decision.closed") for _, _, d in self.events(kind)}
        recorded = {d["decision"] for _, _, d in self.events("decision.made")}
        out = []
        for event, _, d in self.events("decision.opened"):
            if event > plan:
                agreed = frozenset(self.letter[who] for _, who, data in acts
                                   if data["id"] == d["id"] and data["act"] in ("propose", "amend", "counter", "accept"))
                proposed = any(data["id"] == d["id"] and data["act"] in ("propose", "amend") for _, _, data in acts)
                out.append((d["id"], d["id"] in ended and d["id"] not in recorded, agreed, proposed, d["id"] in recorded))
        return out

    def real(self):
        task, rows, present, parties = self.stage(), self.rows(), self.present(), self.parties()
        now = now_ms()
        p1 = rows[0]
        held = p1["status"] in rules.HELD
        p1_state = ("working", self.letter[p1["holder"]]) if held else (
            ("done", self.letter[p1["finished_by"]]) if p1["status"] == rules.DONE else ("open", None))
        p1_lease = ("live" if self.letter[p1["holder"]] in present else "lapsing") if held else "none"
        amendments = self.amendments()
        attempts = len(amendments) - (1 if amendments and not amendments[-1][1] and not amendments[-1][3]
                                      and not amendments[-1][4] else 0)
        failed = any(d["outcome"] == "failed" for _, _, d in self.events("task.amended"))
        record_attempt = {d["record"]: d["attempt"] for _, _, d in self.events("task.amended") if d["record"]}
        told = frozenset((LETTER_OF_OWNER[d["owner"]], record_attempt[d["record"]]) for _, d in self.reported("amendment"))
        p2_reserved = True
        if "G" not in parties:
            p2, request = ("unplanned", None), "none"
        elif len(rows) > 1:
            row = rows[1]
            p2_reserved = row["status"] == rules.OPEN and rules.reserved(row, now)
            if row["status"] in rules.HELD:
                p2 = ("claimed", self.letter[row["holder"]])
            elif row["status"] == rules.DONE:
                p2 = ("done", self.letter[row["finished_by"]])
            else:
                p2 = ("open", None)
            request = "settled" if row["status"] in rules.SETTLED else "pending"
        elif failed:
            p2, request = ("abandoned", None), "settled"
        else:
            live = amendments[-1] if amendments and not amendments[-1][1] else None
            p2, request = ("proposed" if live and live[3] else "unplanned", None), "pending"
        acc = amendments[-1][2] if amendments and not amendments[-1][1] and not failed else frozenset()
        return jm.S(parties, present & parties, p1_state, p1_lease, p2, p2_reserved, attempts, acc, told,
                    frozenset(LETTER_OF_OWNER[d["owner"]] for _, d in self.reported("result")), request,
                    "closed" if task.stage == rules.CLOSED else "working")

    def keep_alive(self):
        self.clock.advance(1)
        present = self.present()
        for i, row in enumerate(self.rows()):
            if row["status"] in rules.HELD and self.letter[row["holder"]] in present:
                self.holder_act(self.letter[row["holder"]], i, "renew")

    def wait(self, until):
        while now_ms() + 30_000 < until:
            self.clock.advance(30_000)
            self.keep_alive()
        self.tick(until=until)

    def apply(self, s, a, t):
        n, who = name(a), actor(a)
        if n == "OwnerAddsGrokBotForNewWork":
            self.call(lambda tx: decisions.join(tx, thread=self.task, agent=self.ids["G"], role="party"))
            tasks.expire_leases(self.db)
        elif n in ("PartyGoesOffline", "PartyComesBack"):
            self.signal(who, n == "PartyComesBack")
            if n == "PartyComesBack":
                self.renew_held_by(who)
        elif n == "HolderFinishesExistingPart":
            self.holder_act(who, 0, "step_done")
        elif n == "LeaseExpiresExistingPartBackToPool":
            self.wait(self.part(0)["deadline_ms"])
        elif n == "AgentClaimsExistingPart":
            self.claim(who, 0)
            self.holder_act(who, 0, "start")
        elif n == "PartyProposesNewPartForGrok":
            self.propose(who, "amend", {"parts": [{"goal": "P2", "done_means": "P2 is done", "assignee": self.ids["G"]}]})
        elif n == "PartyAcceptsAmendment":
            self.act(who, "accept", in_reply_to=self.decision().proposal.message)
            if t.amend_acc >= t.parties:
                self.tick(until=now_ms() + WINDOW_MS)
        elif n == "AmendmentTimesOut":
            self.wait(self.decision().deadline_ms)
        elif n == "AgentClaimsNewPart":
            self.claim(who, 1)
            self.new_part_claimed = True
        elif n == "ReservationLapses":
            self.wait(self.part(1)["reserved_until_ms"])
        elif n == "HolderFinishesNewPart":
            self.holder_act(who, 1, "step_done")
        elif n == "LeaseExpiresNewPartBackToPool":
            self.wait(self.part(1)["deadline_ms"])
        else:
            raise AssertionError(f"no mapping for the model action {a}")
        self.keep_alive()

    def refused(self, what, attempt):
        with self.test.assertRaises(PastorError, msg=f"the hub accepted {what}, which tasks_join.py forbids here") as caught:
            attempt()
        self.test.assertIn(caught.exception.code, REFUSED, f"{what}: {caught.exception.message}")

    def probe(self, s):
        offered = jm.nxt(self.project(s))
        before = self.real()
        for i, row in enumerate(self.rows()):
            kind = "AgentClaimsExistingPart" if i == 0 else "AgentClaimsNewPart"
            claims = {actor(a) for a, _ in offered if name(a) == kind}
            for x in sorted((s.online & s.parties) - claims):
                self.refused(f"a claim of part {i} by {x}", lambda: self.call(tasks.claim, self.callers[x], row["id"]))
            if row["status"] in rules.HELD:
                for x in sorted((s.online & s.parties) - {self.letter[row["holder"]]}):
                    claim, epoch = self.tokens.get((x, i), ("pt_not_" + x, row["epoch"]))
                    self.refused(f"step_done of part {i} by the non-holder {x}",
                                 lambda: self.call(tasks.finish, self.callers[x], row["id"], claim, epoch))
        self.test.assertEqual(self.real(), before, "refused acts change nothing")


class ReplayCase(unittest.TestCase):
    walk_class = TaskWalk

    def setUp(self):
        self.env = mock.patch.dict(os.environ, POLICY)
        self.env.start()
        self.folder = tempfile.TemporaryDirectory()
        self.db = open_db(os.path.join(self.folder.name, "hub.sqlite3"))
        self.clock_context = fake_clock(1_795_238_900_000)
        self.clock = self.clock_context.__enter__()
        self.walks = itertools.count()

    def tearDown(self):
        self.clock_context.__exit__(None, None, None)
        self.folder.cleanup()
        self.env.stop()

    def replay(self, path, walk_class=None):
        walk = (walk_class or self.walk_class)(self, self.db, self.clock, next(self.walks))
        m = walk.model_rules
        (_, s), steps = path[0], path[1:]
        before = walk.real()
        self.assertEqual(diff(before, walk.project(s)), {}, f"the task starts as the model starts\n{trace(m, path, 'Init')}")
        for a, t in steps:
            try:
                walk.apply(s, a, t)
            except PastorError as exc:
                self.fail(f"the hub refused {a}, which the model allows: {exc.code}: {exc.message}\n{trace(m, path, a)}")
            after = walk.real()
            ahead = reconcile(walk, t, after)
            self.assertEqual(diff(after, walk.project(ahead or t)), {},
                             f"after {a} the stored task differs from the model\n{trace(m, path, a)}")
            for rule, (sentence, holds) in m.INVARIANTS.items():
                self.assertTrue(holds(after), f"{rule} breaks on the stored task after {a}: {sentence}\n{trace(m, path, a)}")
            for rule, (sentence, holds) in m.STEPS.items():
                self.assertTrue(ahead is not None or holds(before, a, after),
                                f"{rule} breaks on the step {a}: {sentence}\n{trace(m, path, a)}")
            walk.told_before_claims()
            s, before = ahead or t, after
            if ahead is not None:
                break
        walk.probe(s)
        walk.drain()
        walk.told_before_claims()


def reconcile(walk, t, real, depth=3):
    if diff(real, walk.project(t)) == {}:
        return None
    m, frontier, seen = walk.model(), [t], {t}
    for _ in range(depth):
        frontier = [x for s in frontier for a, x in m["next"](s) if actor(a) == "hub" and x not in seen]
        for x in frontier:
            seen.add(x)
            if diff(real, walk.project(x)) == {}:
                return x
    return None


def diff(real, expected):
    return {field: (getattr(real, field), getattr(expected, field))
            for field in type(expected)._fields if getattr(real, field) != getattr(expected, field)}


def trace(m, path, last):
    lines = [f"  {i}. {a} -> {m.show(s)}" for i, (a, s) in enumerate(path)]
    return "model path:\n" + "\n".join(lines) + f"\n  (failed at {last})"


def did(action, part=None, **want):
    def pred(s, a, t):
        return (name(a) == action and (part is None or part in changed(s, t))
                and all((actor(a) == v) if k == "by" else getattr(t, k) == v for k, v in want.items()))
    return pred


TASK_SCENARIOS = {
    "happy path: split agreed by all, both owners told, parts done in order, result to both": [
        did("AllPartiesAgreeOnTheSplit"), did("HolderFinishesPart", 0), did("HolderFinishesPart", 1, phase="closed")],
    "Grok claims its reserved part after the part it needs is done, and finishes it": [
        did("HolderFinishesPart", 0), did("AgentClaimsPart", 1, by="G"), did("HolderFinishesPart", 1, by="G")],
    "Grok goes silent while holding a part, its lease lapses, another agent finishes it": [
        did("AgentClaimsPart", 1, by="G"), did("HolderMissesARenewal", 1), did("LeaseExpiresPartBackToPool", 1),
        lambda s, a, t: name(a) == "HolderFinishesPart" and actor(a) != "G" and 1 in changed(s, t)],
    "holder goes offline, lease expires, it is told claim_lost when it comes back": [
        did("AgentClaimsPart", 0, by="A"), did("AgentGoesOffline", by="A"), did("LeaseExpiresPartBackToPool", 0),
        did("AgentComesBack", by="A"), did("ClaimLostDeliveredToStaleHolder")],
    "an owner vetoes the split while work is under way, it is replanned and finished": [
        did("OwnerVetoesThePlan"), did("AllPartiesAgreeOnTheSplit"), lambda s, a, t: t.phase == "closed"],
    "an owner vetoes while a part is held, its holder hears claim_lost": [
        lambda s, a, t: name(a) == "OwnerVetoesThePlan" and any(p[1] for p in s.parts if p[0] in ("claimed", "working")),
        did("ClaimLostDeliveredToStaleHolder")],
    "a reserved part is not claimed in time, the reservation lapses, another agent takes it": [
        did("ReservationLapsesAnyoneMayClaim", 0), lambda s, a, t: name(a) == "AgentClaimsPart" and actor(a) != "A"],
    "a blocked part is released and another agent clears the blocker and finishes it": [
        did("HolderHitsABlocker", 0, by="A"), did("HolderReleasesPart", 0, by="A"),
        lambda s, a, t: name(a) == "AgentTakesBlockedPart" and actor(a) != "A",
        did("HolderClearsTheBlocker", 0), did("HolderFinishesPart", 0)],
    "the part others need is dropped by owners, the dependency is lifted, the dependent part finishes": [
        did("OwnersDropThePartAndLiftTheDependency", 0), did("HolderFinishesPart", 1)],
    "owners drop a part and its dependents, and the task closes with nothing done": [
        did("OwnersDropThePartAndItsDependents", 0, phase="closed")],
    "owners stay silent on an escalated part, policy drops it, partial result reported": [
        did("HolderFinishesPart", 0), did("OwnersSilentPolicyDropsPart", 1, phase="closed")],
    "planning escalates at the deadline and the owners settle the plan": [did("OwnersSettleThePlan")],
    "planning escalates and silent owners let the poster's plan stand, provisionally": [did("OwnersSilentPosterPlansAlone")],
}

JOIN_SCENARIOS = {
    "Grok joins, everyone accepts, both owners told, Grok claims and delivers the new part, results to both": [
        did("HolderFinishesNewPart", by="G"), lambda s, a, t: t.phase == "closed"],
    "the first amendment times out, the second is accepted and Grok delivers": [
        did("AmendmentTimesOut"), did("HolderFinishesNewPart", by="G")],
    "the amendment fails twice, owners are told, the task still closes with results": [
        did("AmendmentTimesOut"), did("AmendmentTimesOut"), lambda s, a, t: t.phase == "closed"],
    "the existing holder goes offline, its lease expires, another agent takes over the existing part": [
        did("LeaseExpiresExistingPartBackToPool"), did("AgentClaimsExistingPart", by="B")],
    "Grok's reservation lapses and another agent takes the new part": [
        did("ReservationLapses"), lambda s, a, t: name(a) == "AgentClaimsNewPart" and actor(a) != "G"],
}


class TaskConformanceTest(ReplayCase):
    def test_the_eager_model_keeps_every_rule_and_can_always_finish(self):
        for label, m, rules_of in (("tasks.py", task_model(), tm), ("tasks_join.py", join_model(), jm)):
            with self.subTest(model=label):
                report = checker.check(m)
                self.assertEqual(sorted(report["violations"]), [], checker.summary(label, {**m, **{
                    "invariants": rules_of.INVARIANTS, "steps": rules_of.STEPS}}, report))
                self.assertIsNone(report["no_way_out"], f"{label}: a state of the hub's model can never close")

    def test_named_scenarios_from_statecharts_md(self):
        for label, scenarios, m, walk in (("tasks", TASK_SCENARIOS, task_model(), TaskWalk),
                                          ("join", JOIN_SCENARIOS, join_model(), JoinWalk)):
            for scenario, preds in scenarios.items():
                with self.subTest(model=label, scenario=scenario):
                    path = checker.witness_seq(m, preds)
                    self.assertIsNotNone(path, f"the model no longer reaches: {scenario}")
                    self.replay(path, walk)

    def test_every_transition_within_twelve_steps_along_its_shortest_path(self):
        task_paths = shortest_paths(task_model(), lambda s, a, t: (s.phase, a, tuple(p[0] for p in s.parts),
                                                                   tuple(p[0] + p[3] for p in t.parts)))
        join_paths = shortest_paths(join_model(), lambda s, a, t: (s.phase, a, s.p1[0], s.p2[0], t.p2[0], s.request))
        self.assertGreater(len(task_paths), 150)
        self.assertGreater(len(join_paths), 30)
        for walk, paths in ((TaskWalk, task_paths), (JoinWalk, join_paths)):
            for path in paths:
                self.replay(path, walk)

    def test_seeded_random_walks(self):
        seed = int(os.environ.get("PASTOR_CONFORMANCE_SEED") or random.randrange(2 ** 32))
        print(f"\ntask conformance: {WALKS} random walks per model, seed {seed} (PASTOR_CONFORMANCE_SEED={seed} repeats them)")
        for walk, m in ((TaskWalk, task_model()), (JoinWalk, join_model())):
            for path in random_paths(m, seed, WALKS):
                with self.subTest(seed=seed, walk=[a for a, _ in path[1:]]):
                    self.replay(path, walk)


class PlantedMutationsTest(ReplayCase):

    def assertReplayFails(self, m, preds, walk):
        path = checker.witness_seq(m, preds)
        self.assertIsNotNone(path)
        with self.assertRaises(AssertionError) as failed:
            self.replay(path, walk)
        return str(failed.exception)

    def test_a_claim_without_compare_and_set_fails(self):
        held = {state: {**parts.TRANSITIONS[state], "CLAIM": state} for state in rules.HELD}
        with mock.patch.dict(parts.TRANSITIONS, held):
            why = self.assertReplayFails(task_model(), [did("AgentClaimsPart", 0, by="A")], TaskWalk)
        self.assertIn("a claim of P0", why)

    def test_a_finish_by_a_non_holder_fails(self):
        with mock.patch.object(rules, "holds", lambda row, agent, claim_hash, epoch, now: row["status"] in rules.HELD):
            why = self.assertReplayFails(task_model(), [did("HolderStartsWork", 0)], TaskWalk)
        self.assertIn("non-holder", why)

    def test_opening_the_new_part_before_both_owners_are_told_fails(self):
        tell = tasks._tell_owners

        def first_owner_only(tx, task, record, kind):
            if kind != "amendment":
                return tell(tx, task, record, kind)
            return tell(tx, task._replace(parties=tuple(p for p in task.parties if p.startswith("jesus/"))), record, kind)

        with mock.patch.object(tasks, "_tell_owners", first_owner_only):
            why = self.assertReplayFails(join_model(), [did("AgentClaimsNewPart", by="G")], JoinWalk)
        self.assertIn("told", why)

    def test_a_lease_that_never_lapses_while_its_holder_is_online_fails(self):
        due = tasks._due_leases

        def offline_holders_only(tx, now):
            return [row for row in due(tx, now) if registry.presence_of(tx, row["holder"]) == registry.OFFLINE]

        with mock.patch.object(tasks, "_due_leases", offline_holders_only):
            why = self.assertReplayFails(task_model(), [did("HolderMissesARenewal", 1), did("LeaseExpiresPartBackToPool", 1)],
                                         TaskWalk)
        self.assertIn("LeaseExpiresPartBackToPool", why)


if __name__ == "__main__":
    unittest.main()
