import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from hub import delivery, network, registry
from hub.db import open_db, transaction
from contract.platform import PastorError, fake_clock, new_id
from tests.models import checker
from tests.models import delivery as model
from boardlink import Board
from tests.fake_board import FakeBoard

DEPTH = 12
RANDOM_WALKS = 150
START = 1_800_000_000_000
TICK = 60_000
TTL_MS = model.TTL * TICK + TICK // 2
REPLY_MS = 10 * TICK
DAY = 24 * 60 * TICK
SENDER = "jesus/codex#1"
RECIPIENT = {"local": "jan/claude-code#1", "hosted": "jan/grok"}
CARD_KIND = {"local": "local_harness", "hosted": "hosted_agent"}
SENT, DELIVERED, READ, EXPIRED, UNANSWERED = "sent", "delivered", "read", "expired", "unanswered"
ENDED = ("acked", EXPIRED, UNANSWERED)
OFFLINE = "offline"
PRESENCE = {"idle": "idle", "thinking": "busy_interruptible", "in_tool": "busy_uninterruptible", "offline": OFFLINE,
            "sleeping": "asleep"}
SETUP = {("local", "idle"): ("session_start",), ("local", "in_tool"): ("session_start", "prompt", "tool_start"),
         ("local", "offline"): (), ("hosted", "sleeping"): ("webhook_healthy",), ("hosted", "offline"): ()}
WAKE = {"local": "prompt", "hosted": "wake"}


class World:
    def __init__(self, db, clock, kind: str, life: str):
        self.db, self.clock, self.kind = db, clock, kind
        self.recipient = RECIPIENT[kind]
        with transaction(db) as tx:
            self.sender = self._join(tx, SENDER, "jesus", "local_harness")
            registry.record_signal(tx, SENDER, "session_start")
            self.caller = self._join(tx, self.recipient, "jan", CARD_KIND[kind])
            for signal in SETUP[(kind, life)]:
                registry.record_signal(tx, self.recipient, signal)
            self.message = delivery.send(tx, self.sender, {
                "id": new_id(), "from": SENDER, "to": [{"kind": "agent", "id": self.recipient}], "act": "ask",
                "text": "Which test database do the refunds tests use?", "ttl_ms": START + TTL_MS,
                "reply_by_ms": START + REPLY_MS})["message"]

    @staticmethod
    def _join(tx, agent: str, owner: str, kind: str):
        role = "hosted" if kind == "hosted_agent" else "agent"
        network.found(tx, owner)
        token = registry.register_agent(tx, {"agent": agent, "owner": owner, "space": "demo", "kind": kind}, role)
        return registry.authenticate(tx, token)

    def signal(self, name: str) -> None:
        with transaction(self.db) as tx:
            registry.record_signal(tx, self.recipient, name)

    def mark(self, state: str, via=None) -> None:
        with transaction(self.db) as tx:
            delivery.mark(tx, self.caller, self.message["id"], state, via)

    def tick(self, advance_ms: int = 0) -> None:
        self.clock.advance(advance_ms)
        delivery.expire_due(self.db)

    def pull(self) -> None:
        self.signal("wake")
        with transaction(self.db) as tx:
            delivery.inbox(tx, self.caller, via="webhook")

    def reply(self) -> None:
        with transaction(self.db) as tx:
            delivery.send(tx, self.caller, {"id": new_id(), "from": self.recipient, "act": "answer",
                                            "to": [{"kind": "agent", "id": SENDER}], "text": "SQLite in a temp dir",
                                            "in_reply_to": self.message["id"]})

    def nudge(self) -> None:
        self.tick(max(0, self.message["reply_by_ms"] - self.clock.ms))
        self.signal(WAKE[self.kind])

    def read(self) -> dict:
        with transaction(self.db, write=False) as tx:
            rows = tx.execute("SELECT type, data FROM events WHERE type IN ('message.sent', 'receipt.updated') "
                              "ORDER BY id").fetchall()
            presence = registry.presence_of(tx, self.recipient)
        events = [(row["type"], json.loads(row["data"])) for row in rows]
        mid = self.message["id"]
        trail = [d["state"] for t, d in events if t == "receipt.updated" and d["message"] == mid
                 and d["recipient"] == self.recipient]
        told = [d["data"][0]["value"]["notice"] for t, d in events if t == "message.sent"
                and d["from"] == delivery.HUB and d["to"] == [{"kind": "agent", "id": SENDER}]
                and d["data"][0]["value"]["message"] == mid]
        copies = [d for t, d in events if t == "message.sent" and d["id"] == mid]
        return {"state": trail[-1], "presence": presence, "told": told, "copies": len(copies)}

    def refused(self, state: str, via=None) -> bool:
        try:
            self.mark(state, via)
        except PastorError as exc:
            return exc.code == "invalid_state"
        return False


ACTIONS = {
    "SessionStarts": lambda w: w.signal("session_start"),
    "OwnerSendsPrompt": lambda w: w.signal("prompt"),
    "ToolStarts": lambda w: w.signal("tool_start"),
    "ToolFinishes": lambda w: w.signal("tool_end"),
    "TurnEnds": lambda w: w.signal("turn_end"),
    "SessionEnds": lambda w: w.signal("session_end"),
    "AgentGoesOffline": lambda w: w.signal("webhook_fails_3x"),
    "AgentComesOnline": lambda w: w.signal("webhook_healthy"),
    "AgentFinishesRun": lambda w: w.signal("run_end"),
    "DaemonCrashes": lambda w: None,
    "SupervisorRestartsDaemon": lambda w: None,
    "HookTimesOutAnswerLost": lambda w: None,
    "WebhookFailsRetryLater": lambda w: None,
    "InjectedAtToolBoundary": lambda w: w.mark(DELIVERED, "tool_boundary_hook"),
    "ResentBeforeSeenSameId": lambda w: w.mark(DELIVERED, "tool_boundary_hook"),
    "IdleWaiterWakesSession": lambda w: (w.mark(DELIVERED, "rewake_waiter"), w.signal("prompt")),
    "WebhookWakesAgent": lambda w: w.pull(),
    "ModelReadsIt": lambda w: w.mark(READ),
    "RecipientReplies": lambda w: w.reply(),
    "TimePasses": lambda w: w.tick(TICK),
    "TtlExpiresSenderTold": lambda w: w.tick(TICK),
    "ReplyDeadlineNudgeWakesAgain": lambda w: w.nudge(),
    "ReplyDeadlinePassesSenderTold": lambda w: w.tick(delivery.NUDGE_GRACE_MS),
}


class Walker:
    def __init__(self, folder: str):
        self.folder = folder
        self.template = os.path.join(folder, "template.sqlite3")
        open_db(self.template)
        self.walked = 0
        self.board = FakeBoard()

    def walk(self, path) -> None:
        self.walked += 1
        file = os.path.join(self.folder, f"walk{self.walked}.sqlite3")
        shutil.copyfile(self.template, file)
        db = open_db(file)
        db.board = Board(self.board.url, self.board.token)
        try:
            with fake_clock(START) as clock:
                first = path[0][1]
                world = World(db, clock, first.kind, first.life)
                before = world.read()
                self.check(path, 0, first, before, before, world)
                for i, (action, state) in enumerate(path[1:], 1):
                    ACTIONS[action](world)
                    after = world.read()
                    self.check(path, i, state, before, after, world)
                    before = after
                world.tick(DAY)
                world.tick(DAY)
                end = world.read()
                assert end["state"] in ENDED, self.why(path, len(path) - 1, "CanAlwaysFinish", end)
                assert end["state"] not in (EXPIRED, UNANSWERED) or end["told"] == [end["state"]], \
                    self.why(path, len(path) - 1, "NeverLostSilently after the clock ran out", end)
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(file + suffix):
                    os.remove(file + suffix)

    def check(self, path, i: int, s, before: dict, after: dict, world: World) -> None:
        assert after["state"] == s.msg, self.why(path, i, f"receipt is {after['state']}, model says {s.msg}", after)
        assert after["presence"] == PRESENCE[s.life], self.why(path, i, "presence differs from the model", after)
        assert after["copies"] == 1, self.why(path, i, "a repeated id never creates a second message", after)
        assert after["state"] not in (EXPIRED, UNANSWERED) or after["told"] == [after["state"]], \
            self.why(path, i, "NeverLostSilently: the sender is told exactly once", after)
        assert not (before["state"] == SENT and after["state"] == DELIVERED and before["presence"] == OFFLINE), \
            self.why(path, i, "NoDeliveryWhileOffline", after)
        if after["state"] == SENT:
            assert world.refused(READ), self.why(path, i, "read before delivered must be refused", after)
            if after["presence"] == OFFLINE:
                assert world.refused(DELIVERED, "tool_boundary_hook"), \
                    self.why(path, i, "NoDeliveryWhileOffline: the hub must refuse the report", after)
        if after["state"] not in ENDED:
            deadline = world.message["ttl_ms"] if after["state"] == SENT else world.message["reply_by_ms"]
            assert deadline is not None, self.why(path, i, "CanAlwaysFinish: an open receipt has a deadline", after)

    @staticmethod
    def why(path, i: int, rule: str, seen: dict) -> str:
        steps = " -> ".join(action for action, _ in path[1:i + 1]) or "the start"
        return f"{rule} after {steps} from {model.show(path[0][1])}; hub shows {seen}"


def edge_paths():
    spec = model.model()
    report = checker.check(spec)
    depth = {s: 0 for s in spec["init"]}
    frontier = list(spec["init"])
    while frontier:
        nxt = []
        for s in frontier:
            for _, t in spec["next"](s):
                if t not in depth:
                    depth[t] = depth[s] + 1
                    nxt.append(t)
        frontier = nxt
    unseen = {"DaemonCrashes", "SupervisorRestartsDaemon", "HookTimesOutAnswerLost", "WebhookFailsRetryLater"}
    paths, keys = [], set()
    for edge in report["_edges"]:
        if depth[edge[0]] >= DEPTH:
            continue
        path = checker.witness_seq(spec, [lambda s, a, t, edge=edge: (s, a, t) == edge])
        start = path[0][1]
        key = (start.kind, start.life, tuple(a for a, _ in path[1:] if a not in unseen))
        if key not in keys:
            keys.add(key)
            paths.append(path)
    return paths, len(report["_edges"])


def random_paths(seed: int, count: int):
    spec, rng, paths = model.model(), random.Random(seed), []
    for _ in range(count):
        state = rng.choice(spec["init"])
        path = [("Init", state)]
        for _ in range(DEPTH):
            options = spec["next"](state)
            if not options:
                break
            action, state = rng.choice(options)
            path.append((action, state))
        paths.append(path)
    return paths


SCENARIOS = {
    "a busy local agent gets it at the next tool boundary": ["InjectedAtToolBoundary"],
    "a hook answer is lost and the message is re-sent with the same id":
        ["HookTimesOutAnswerLost", "InjectedAtToolBoundary", "ResentBeforeSeenSameId"],
    "an idle local session is woken by the waiter": ["IdleWaiterWakesSession"],
    "the daemon restarts, then the message is delivered":
        ["DaemonCrashes", "SupervisorRestartsDaemon", "InjectedAtToolBoundary"],
    "a hosted agent is woken by the webhook and replies": ["WebhookWakesAgent", "RecipientReplies"],
    "a webhook fails once, is retried, and delivers": ["WebhookFailsRetryLater", "WebhookWakesAgent"],
    "a hosted agent ignores it, is nudged once, and the sender is told":
        ["WebhookWakesAgent", "ReplyDeadlineNudgeWakesAgain", "ReplyDeadlinePassesSenderTold"],
    "a peer stays offline until the TTL and the sender is told": [("TtlExpiresSenderTold", "offline")],
}


def step(want):
    action, life = want if isinstance(want, tuple) else (want, None)
    return lambda s, a, t: a == action and life in (None, s.life)


class DeliveryConformanceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.walker = Walker(folder.name)
        self.addCleanup(self.walker.board.close)

    def test_the_model_itself_holds(self):
        report = checker.check(model.model())
        self.assertEqual((report["violations"], report["deadlocks"], report["no_way_out"]), ({}, None, None))

    def test_every_edge_within_depth_12_holds_on_the_real_hub(self):
        paths, edges = edge_paths()
        self.assertGreater(len(paths), 500)
        for path in paths:
            self.walker.walk(path)
        self.assertEqual(self.walker.walked, len(paths), f"{edges} model edges")

    def test_seeded_random_walks_hold_on_the_real_hub(self):
        seed = int(os.environ.get("PASTOR_SEED") or random.randrange(2 ** 32))
        print(f"\ndelivery conformance: random walks with PASTOR_SEED={seed}", file=sys.stderr)
        for path in random_paths(seed, RANDOM_WALKS):
            self.walker.walk(path)

    def test_the_documented_scenarios_hold_on_the_real_hub(self):
        spec = model.model()
        for name, actions in SCENARIOS.items():
            with self.subTest(name):
                path = checker.witness_seq(spec, [step(want) for want in actions])
                self.assertIsNotNone(path, name)
                self.walker.walk(path)

    def test_the_walk_fails_when_expire_due_stops_telling_the_sender(self):
        spec, tell = model.model(), delivery._tell

        def nudges_only(tx, kind, message, space, recipients, now):
            if kind == delivery.NUDGE:
                tell(tx, kind, message, space, recipients, now)

        for ending in ("TtlExpiresSenderTold", "ReplyDeadlinePassesSenderTold"):
            with self.subTest(ending):
                path = checker.witness_seq(spec, [lambda s, a, t: a == ending])
                self.walker.walk(path)
                with mock.patch.object(delivery, "_tell", nudges_only), \
                        self.assertRaisesRegex(AssertionError, "NeverLostSilently"):
                    self.walker.walk(path)


if __name__ == "__main__":
    unittest.main()
