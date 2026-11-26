import json
import os
import sys
import time
import unittest
from unittest import mock
from urllib.parse import quote

from contract.platform import now_ms
from hub.db import open_db
from hub.network import sharing
from hub.watcher import handoff, watch_tick
from local.daemon import takeover
from tests.fake_hub import LocalDaemon
from tests.task_support import JAN, JESUS, SPACE, HeldCase, TaskHubCase, git, record

TAKER = "jan/claude-code#tk1"
HOURS_3 = 3 * 60 * 60 * 1000


def taker(**changes) -> handoff.Taker:
    base = handoff.Taker(agent=TAKER, owner="jan", harness="claude-code", takeover=True, presence="idle",
                         presence_ms=1, usage="ok", utilization=0.3, member=True, reads=True, offered=False,
                         handed_back=False, running=0, today=0,
                         terms=sharing.Terms(take="on", sessions="on", repos=(SPACE,)))
    return base._replace(**changes)


PAUSE = handoff.Pause(task="t_1", space=SPACE, origin="jesus", paused_by=JESUS, reason="usage_low", epoch=1,
                      sharing_on=True, give="window", now=now_ms())


class EligibilityTest(unittest.TestCase):
    def test_each_rule_refuses_an_agent_on_its_own_and_the_paused_owners_agents_come_first(self):
        quiet = {"from": "00:00", "to": "23:59", "tz": "UTC"}
        rows = [
            (taker(), PAUSE, None),
            (taker(member=False), PAUSE, "not_a_member"),
            (taker(reads=False), PAUSE, "cannot_read"),
            (taker(presence="offline"), PAUSE, "offline"),
            (taker(harness=None), PAUSE, "no_intent_hook"),
            (taker(offered=True), PAUSE, "offered_in_this_pause"),
            (taker(handed_back=True), PAUSE, "handed_back_in_this_pause"),
            (taker(usage="low"), PAUSE, "usage_not_ok"),
            (taker(terms=taker().terms._replace(sessions="off")), PAUSE, "takeover_sessions_off"),
            (taker(owner="jesus", takeover=False, presence="busy_interruptible"), PAUSE, "session_busy"),
            (taker(), PAUSE._replace(sharing_on=False), "token_sharing_off"),
            (taker(), PAUSE._replace(give="never"), "owner_never_gives"),
            (taker(terms=taker().terms._replace(take="off")), PAUSE, "allow_off"),
            (taker(terms=taker().terms._replace(repos=("github.com/acme/other",))), PAUSE, "repository_not_listed"),
            (taker(terms=taker().terms._replace(quiet_hours=quiet)), PAUSE, "quiet_hours"),
            (taker(running=1), PAUSE, "at_once_cap"),
            (taker(today=3), PAUSE, "daily_cap"),
            (taker(utilization=0.5), PAUSE, "reserve_line"),
            (taker(takeover=False), PAUSE, "not_a_takeover_session"),
            (taker(holding=1), PAUSE, "takeover_busy"),
            (taker(owner="jesus", takeover=False, terms=sharing.DEFAULT), PAUSE._replace(sharing_on=False), None),
        ]
        for one, pause, expected in rows:
            with self.subTest(expected=expected, taker=one):
                self.assertEqual(handoff.refusal(one, pause), expected)
        own = taker(agent="jesus/codex#1", owner="jesus", utilization=0.9, presence_ms=50)
        idle_longer = taker(agent="jan/claude-code#tk2", utilization=0.3, presence_ms=1)
        ranked = sorted([taker(presence_ms=9), idle_longer, own], key=lambda t: handoff.rank(t, PAUSE))
        self.assertEqual([t.agent for t in ranked], ["jesus/codex#1", "jan/claude-code#tk2", TAKER])


class HandoffCase(TaskHubCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"PASTOR_HANDOFF_OFFER_S": "60"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tokens[TAKER] = self.takeover_agent("jan", TAKER)

    def takeover_agent(self, owner: str, agent: str) -> str:
        card = {"agent": agent, "owner": owner, "space": SPACE, "kind": "local_harness", "harness": "claude-code",
                "takeover": True}
        token = self.ok("/v1/agents/register", card, self.hub.owner_tokens[owner])["token"]
        self.ok("/v1/agents/signal", {"signal": "session_start"}, token)
        return token

    def put(self, path: str, body: dict, owner: str) -> dict:
        status, answer = self.hub.post(path, body, self.hub.owner_tokens[owner], method="PUT")
        self.assertEqual(status, 200, answer)
        return answer

    def share(self, jesus: dict = None, jan: dict = None) -> None:
        self.put("/v1/network/settings", {"token_sharing": "on"}, "jesus")
        self.put("/v1/network/me/handoffs", {"give": "auto", **(jesus or {})}, "jesus")
        self.put("/v1/network/me/handoffs", {"take": "on", "sessions": "on", **(jan or {})}, "jan")

    def paused(self, reason: str = "usage_low", resets_in_ms: int = HOURS_3) -> dict:
        held = self.claimed()
        paused = record(held["task"], 1, kind="paused", reason=reason, resets_at_ms=now_ms() + resets_in_ms)
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": paused}, self.tokens[JESUS])
        return held

    def tick(self) -> None:
        watch_tick(self.hub.db)

    def offer(self, task: str) -> dict:
        return self.get(f"/v1/tasks/{task}", self.hub.owner_tokens["jesus"])

    def notices(self, owner: str, kind: str) -> list:
        with self.hub.db.connect() as db:
            rows = db.execute("SELECT m.body FROM messages m JOIN receipts r ON r.message = m.id WHERE r.recipient = ? "
                              "AND m.body LIKE ?", (owner, f'%"handoff_{kind}"%')).fetchall()
        return [row[0] for row in rows]


class HandoffTest(HandoffCase):
    def test_a_paused_task_walks_the_handoff_chart_as_Handoff_tla_does(self):
        self.share(jesus={"give": "window", "window_s": 3600})
        self.takeover_agent("jan", "jan/claude-code#tk2")
        held = self.paused()
        self.tick()
        shown = self.offer(held["task"])
        self.assertEqual((shown["state"], shown["handoff"]["agent"]), ("offered", TAKER))
        first = shown["handoff"]["id"]
        labels = self.board.message(held["board_task"])["labels"]
        self.assertEqual((labels["pastor.handoff"], labels["pastor.reserved"]), (first, TAKER))
        self.assertEqual(self.hub.post(f"/v1/handoffs/{first}/claim", {}, self.tokens[TAKER])[0], 409)
        self.assertEqual(self.hub.post(f"/v1/handoffs/{first}/veto", {}, self.hub.owner_tokens["jan"])[0], 403)
        self.ok(f"/v1/handoffs/{first}/veto", {"reason": "mine"}, self.hub.owner_tokens["jesus"])
        self.tick()
        self.assertEqual((self.offer(held["task"])["state"], self.offer(held["task"])["handoff"]), ("paused", None))

        resumed = self.ok(f"/v1/tasks/{held['task']}/resume", {}, self.tokens[JESUS])
        self.put("/v1/network/me/handoffs", {"give": "auto"}, "jesus")
        paused = record(held["task"], 2, kind="paused", reason="stopped")
        self.ok(f"/v1/tasks/{held['task']}/records", {"claim": resumed["claim"], "record": paused},
                self.tokens[JESUS])
        self.tick()
        second = self.offer(held["task"])["handoff"]["id"]
        taken = self.ok(f"/v1/handoffs/{second}/claim", {}, self.tokens[TAKER])
        self.assertEqual((taken["task"]["state"], taken["task"]["controller"]), ("working", TAKER))
        self.assertEqual(self.hub.post(f"/v1/tasks/{held['task']}/renew", {"claim": resumed["claim"]},
                                       self.tokens[JESUS])[0], 409)
        self.ok(f"/v1/tasks/{held['task']}/renew", {"claim": taken["claim"]}, self.tokens[TAKER])
        self.assertEqual(self.board.message(held["board_task"])["labels"]["pastor.takeover"], TAKER)
        self.assertEqual(len(self.notices("jesus", "moved")), 1)
        with self.hub.db.connect() as db:
            self.assertEqual(db.execute("SELECT hops FROM tasks WHERE id = ?", (held["task"],)).fetchone()[0], 1)

    def test_a_claim_wins_once_only_while_its_offer_is_open_and_its_taker_still_fits(self):
        self.share(jan={"at_once": 5})
        ends = {
            "vetoed": lambda task, offer: self.ok(f"/v1/handoffs/{offer}/veto", {}, self.hub.owner_tokens["jesus"]),
            "resumed": lambda task, offer: self.ok(f"/v1/tasks/{task}/resume", {}, self.tokens[JESUS]),
            "expired": lambda task, offer: self.expire(offer),
            "allow_off": lambda task, offer: self.put("/v1/network/me/handoffs", {"take": "off"}, "jan"),
            "taker_low": lambda task, offer: self.ok(f"/v1/agents/{quote(TAKER, safe='')}/usage", {
                "state": "low", "utilization": 0.95, "window": "five_hour", "resets_at_ms": now_ms() + HOURS_3,
                "source": "status_line"}, self.tokens[TAKER]),
            "claimed": lambda task, offer: self.ok(f"/v1/handoffs/{offer}/claim", {}, self.tokens[TAKER]),
        }
        controllers = {}
        for end, act in ends.items():
            with self.subTest(end):
                self.put("/v1/network/me/handoffs", {"take": "on"}, "jan")
                self.ok(f"/v1/agents/{quote(TAKER, safe='')}/usage", {"state": "ok", "utilization": 0.1, "source": "status_line"},
                        self.tokens[TAKER])
                task = self.paused(reason="stopped")["task"]
                self.tick()
                offer = self.offer(task)["handoff"]["id"]
                act(task, offer)
                status, refused = self.hub.post(f"/v1/handoffs/{offer}/claim", {}, self.tokens[TAKER])
                controllers[end] = (status, refused["error"], self.offer(task)["state"], self.offer(task)["controller"])
        self.assertEqual(controllers, {"claimed": (409, "claim_lost", "working", TAKER),
                                       "vetoed": (409, "claim_lost", "paused", None),
                                       "resumed": (409, "claim_lost", "working", JESUS),
                                       "expired": (409, "claim_lost", "paused", None),
                                       "allow_off": (403, "forbidden", "paused", None),
                                       "taker_low": (403, "forbidden", "paused", None)})
        self.assertEqual(self.hub.post(f"/v1/handoffs/{offer}/claim", {}, self.tokens[JAN])[0], 404)

    def expire(self, offer: str) -> None:
        with self.hub.db.connect() as db:
            db.execute("UPDATE handoffs SET deadline_ms = ? WHERE id = ?", (now_ms() - 1, offer))
            db.commit()

    def test_with_nobody_to_take_it_the_owner_is_told_once_and_nothing_of_others(self):
        self.share(jan={"repos": ["github.com/acme/secret"]})
        held = self.paused()
        for _ in range(3):
            self.tick()
        told = self.notices("jesus", "nobody")
        self.assertEqual(len(told), 1)
        self.assertIn("no teammate's agent can take it now", told[0])
        for private in ("acme/secret", "jan", "allow", "quiet", "reserve", "cap"):
            self.assertNotIn(private, told[0])
        self.assertEqual(self.offer(held["task"])["state"], "paused")

    def test_a_usage_pause_that_resets_soon_waits_for_its_own_agent(self):
        self.share()
        held = self.paused(reason="usage_limit", resets_in_ms=60 * 1000)
        self.tick()
        self.assertEqual((self.offer(held["task"])["state"], self.notices("jesus", "nobody")), ("paused", []))

    def test_the_watcher_carries_on_a_handoff_from_the_stored_rows_after_a_restart(self):
        self.share(jesus={"give": "window", "window_s": 1})
        held = self.paused()
        self.tick()
        offer = self.offer(held["task"])["handoff"]["id"]
        self.assertIsNone(self.get("/v1/handoffs/next", self.tokens[TAKER]))
        restarted = open_db(self.hub.db.path)
        restarted.board = self.hub.db.board
        time.sleep(1.1)
        watch_tick(restarted)
        self.assertEqual(self.get("/v1/handoffs/next", self.tokens[TAKER])["handoff"], offer)
        self.ok(f"/v1/handoffs/{offer}/claim", {}, self.tokens[TAKER])


    def test_the_owners_veto_setting_decides_when_the_taker_is_woken(self):
        self.share()
        woken = {}
        for give in ("auto", "window", "ask", "never"):
            self.put("/v1/network/me/handoffs", {"give": give, "window_s": 1}, "jesus")
            task = self.paused(reason="stopped")["task"]
            self.tick()
            offer = self.offer(task)["handoff"]
            seen = [self.get("/v1/handoffs/next", self.tokens[TAKER])]
            time.sleep(1.1)
            self.tick()
            seen.append(self.get("/v1/handoffs/next", self.tokens[TAKER]))
            if give == "ask":
                self.ok(f"/v1/handoffs/{offer['id']}/approve", {}, self.hub.owner_tokens["jesus"])
                seen.append(self.get("/v1/handoffs/next", self.tokens[TAKER]))
            woken[give] = [bool(next_one) and next_one["handoff"] == offer["id"] for next_one in seen]
            if offer:
                self.ok(f"/v1/handoffs/{offer['id']}/veto", {}, self.hub.owner_tokens["jesus"])
        self.assertEqual(woken, {"auto": [True, True], "window": [False, True], "ask": [False, False, True],
                                 "never": [False, False]})
        self.assertIn("never to go to teammates", self.notices("jesus", "nobody")[0])

    def test_a_takeover_handed_back_by_its_taker_or_past_the_reserve_line_is_not_offered_back(self):
        self.share(jan={"at_once": 5})
        self.tokens["jan/claude-code#tk2"] = self.takeover_agent("jan", "jan/claude-code#tk2")
        taken = {}
        for _ in range(2):
            held = self.paused(reason="stopped")
            self.tick()
            offer = self.offer(held["task"])["handoff"]
            taken[held["task"]] = (offer["agent"], self.ok(f"/v1/handoffs/{offer['id']}/claim", {},
                                                           self.tokens[offer["agent"]])["claim"])
        stopped, reserve = ({"task": task} for task in taken)
        status, _ = self.hub.post(f"/v1/tasks/{stopped['task']}/hand-back", {}, self.hub.owner_tokens["jesus"])
        self.assertEqual(status, 403)
        self.ok(f"/v1/tasks/{stopped['task']}/hand-back", {"reason": "my machine"}, self.hub.owner_tokens["jan"])
        self.tick()
        agent, claim = taken[reserve["task"]]
        self.ok(f"/v1/agents/{quote(agent, safe='')}/usage",
                {"state": "ok", "utilization": 0.6, "window": "five_hour", "source": "status_line"}, self.tokens[agent])
        checkin = record(reserve["task"], 2, agent=agent, kind="checkin")
        self.ok(f"/v1/tasks/{reserve['task']}/records", {"claim": claim, "record": checkin}, self.tokens[agent])
        self.ok(f"/v1/agents/{quote(agent, safe='')}/usage", {"state": "ok", "utilization": 0.1, "source": "status_line"},
                self.tokens[agent])
        self.tick()
        for held, last in ((stopped, ("paused", "handed_back")), (reserve, ("checkin", None))):
            shown = self.offer(held["task"])
            self.assertEqual((shown["state"], shown["paused"]["reason"], shown["handoff"]),
                             ("paused", "handed_back", None))
            kept = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JESUS])["records"]
            self.assertEqual((kept[0]["agent"], (kept[-1]["kind"], kept[-1]["reason"])), (JESUS, last))

    def test_a_task_stops_moving_after_three_moves_and_its_owner_is_told_once(self):
        self.share(jan={"at_once": 5})
        self.tokens["jan/claude-code#tk2"] = self.takeover_agent("jan", "jan/claude-code#tk2")
        task = self.paused(reason="stopped")["task"]
        takers = []
        for seq in (2, 3, 4):
            self.tick()
            offer = self.offer(task)["handoff"]
            claim = self.ok(f"/v1/handoffs/{offer['id']}/claim", {}, self.tokens[offer["agent"]])["claim"]
            takers.append(offer["agent"])
            paused = record(task, seq, agent=offer["agent"], kind="paused", reason="stopped")
            self.ok(f"/v1/tasks/{task}/records", {"claim": claim, "record": paused}, self.tokens[offer["agent"]])
        self.tick()
        self.tick()
        self.assertEqual(takers, [TAKER, "jan/claude-code#tk2", TAKER])
        self.assertEqual((self.offer(task)["state"], self.offer(task)["handoff"]), ("paused", None))
        self.assertEqual(len(self.notices("jesus", "hops")), 1)

FAKE_CLAUDE = """#!{python}
import json, os, sys
with open({log!r}, "a") as out:
    out.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": sys.stdin.read(),
                          "env": sorted(k + "=" + v for k, v in os.environ.items())}}) + "\\n")
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "ok"}}))
"""


class TakeoverTest(HeldCase):
    def test_a_handoff_wake_claims_once_and_starts_one_session_in_the_takeover_clone_with_only_the_record(self):
        jan_checkout = os.path.join(self.folder, "jan-checkout")
        git(self.folder, "clone", "-q", self.origin, jan_checkout)
        jan_home = os.path.join(self.folder, "jan-home")
        os.makedirs(os.path.join(jan_home, "takeovers"))
        with open(os.path.join(jan_home, "takeovers.json"), "w") as out:
            json.dump([jan_checkout], out)
        for name in ("claude-settings.json", "claude-mcp.json"):
            with open(os.path.join(jan_home, "takeovers", name), "w") as out:
                out.write("{}")
        log, fake = os.path.join(self.folder, "claude.log"), os.path.join(self.folder, "claude")
        with open(fake, "w") as out:
            out.write(FAKE_CLAUDE.format(python=sys.executable, log=log))
        os.chmod(fake, 0o755)
        patcher = mock.patch.dict(os.environ, {"PASTOR_CLAUDE_BIN": fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        jan = LocalDaemon(self.hub.url, self.hub.owner_tokens["jan"], owner="jan", home=jan_home, space=SPACE)
        self.addCleanup(jan.close)
        owners = self.hub.owner_tokens
        for path, body, owner in (("/v1/network/settings", {"token_sharing": "on"}, "jesus"),
                                  ("/v1/network/me/handoffs", {"give": "auto"}, "jesus"),
                                  ("/v1/network/me/handoffs", {"take": "on", "sessions": "on"}, "jan")):
            self.assertEqual(self.hub.post(path, body, owners[owner], method="PUT")[0], 200)

        session = "s-jesus-first"
        self.hook(session, "session_start")
        task = self.daemon.local("pastor_task", {"action": "create", "text": "Add the refunds export"},
                                 self.caller(session))[1]["id"]
        self.daemon.local("pastor_task", {"action": "claim", "task": task}, self.caller(session))
        self.edit(session, "refunds.py", "def refund(amount):\n    return amount\n")
        status, _ = self.daemon.local("pastor_task", {"action": "pause", "task": task, "text": "refund next"},
                                      self.caller(session))
        self.assertEqual(status, 200)
        self.wait_for(lambda: self.task(task)["state"] == "paused")
        watch_tick(self.hub.db)
        wake = self.wait_for(lambda: next((e for e in self.events(owners["jan"]) if e["type"] == "wake.queued"
                                           and e["data"]["reason"] == "handoff"), None))
        jan.daemon.on_event(wake)
        jan.daemon.on_event(wake)
        first = self.wait_for(lambda: self.runs(log))[0]
        time.sleep(1.0)
        started = [run for run in self.runs(log) if "--session-id" in run["argv"]]
        self.assertEqual(len(started), 1)
        claimed = [e["actor"] for e in self.events(owners["jan"]) if e["type"] == "handoff.claimed"]
        self.assertEqual([actor.split("#")[0] for actor in claimed], ["jan/claude-code"])
        clone = os.path.join(jan_home, "takeovers", "github.com-acme-payments-5d2d0c30")
        self.assertEqual(os.path.realpath(first["cwd"]), os.path.realpath(clone))
        snapshot = self.records(task)[0]["snapshot"]
        for step in ("The task: Add the refunds export", "git pull --ff-only origin main", f"git fetch origin {snapshot['ref']}", "shasum -a 256",
                     "git apply -3", "pastor_task(action=\"complete\""):
            self.assertIn(step, first["prompt"])
        outside = jan.hook("/hook/pre-tool", {"session_id": first["argv"][first["argv"].index("--session-id") + 1],
                                              "cwd": clone, "hook_event_name": "PreToolUse", "tool_name": "Write",
                                              "tool_input": {"file_path": os.path.join(jan_checkout, "mine.py"),
                                                             "content": "x = 1\n"}})
        self.assertIn("works only in its own clone", json.dumps(outside))
        mine = self.daemon.daemon.state.sessions[f"claude-code:{session}"]
        for private in (self.repo, os.path.join(self.folder, "home"), session, mine.transcript):
            with self.subTest(private=private):
                self.assertNotIn(private, first["prompt"])
                self.assertFalse([item for item in first["env"] if private in item])

    def events(self, token: str) -> list:
        with self.hub.db.connect() as db:
            rows = db.execute("SELECT id, space, type, actor, data, thread, at_ms FROM events ORDER BY id").fetchall()
        return [{"id": str(r[0]), "space": r[1], "type": r[2], "actor": r[3], "data": json.loads(r[4]), "thread": r[5],
                 "at_ms": r[6]} for r in rows]

    def runs(self, log: str) -> list:
        if not os.path.exists(log):
            return []
        with open(log) as file:
            return [json.loads(line) for line in file if line.strip()]

    def test_the_takeover_prompt_applies_only_a_well_formed_snapshot_of_the_newest_saved_record(self):
        good = record("t_1", 1, kind="paused", reason="usage_low",
                      snapshot={"ref": "refs/pastor/work/t_1", "commit": "c0ffee12", "taken_at_ms": 1})
        late = record("t_1", 2, kind="late_work")
        forged = {**good, "base": "HEAD;touch /tmp/pwned;:"}
        steps = {name: takeover.prompt("t_1", "Add refunds", records, "main").split("The work record")[0]
                 for name, records in (("late", [good, late]), ("forged", [forged]))}
        self.assertIn("git fetch origin refs/pastor/work/t_1", steps["late"])
        self.assertNotIn("touch", steps["forged"])
        self.assertIn("nothing to apply", steps["forged"])
