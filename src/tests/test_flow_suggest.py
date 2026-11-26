import json
import unittest

from boardlink import Board, encode_mention
from hub import registry
from hub.board import follow_step, tasks
from hub.db import transaction
from tests.support import logged
from tests.task_support import CHANNEL, JAN, JESUS, SPACE, TaskHubCase, record

LEDGER = "github.com/acme/ledger"
ANA = "ana/claude"
HOSTED = "jan/hosted"


class SuggestCase(TaskHubCase):
    def setUp(self):
        super().setUp()
        self.tokens[HOSTED] = self.hub.register("jan", HOSTED, SPACE, kind="hosted_agent")
        with transaction(self.hub.db) as tx:
            registry.record_signal(tx, HOSTED, "webhook_healthy")
        frontend = self.hub.frontend_tokens["jesus"]
        for login, repos in (("ana", [LEDGER]), ("rob", [SPACE])):
            self.ok("/v1/network/invite", {"login": login}, self.hub.owner_tokens["jesus"])
            self.hub.owner_tokens[login] = self.ok("/v1/network/join", {"login": login}, frontend)["token"]
            self.ok("/v1/network/access", {"login": login, "repos": repos}, frontend)
        self.tokens[ANA] = self.hub.register("ana", ANA, LEDGER)
        self.tokens["jesus/ledger"] = self.hub.register("jesus", "jesus/ledger", LEDGER)
        self.ok("/v1/network/remove", {"login": "rob"}, self.hub.owner_tokens["jesus"])
        follow_step(self.hub.db)

    def mention(self, profile: str) -> str:
        return encode_mention(self.board.message(self.board.post(channel=CHANNEL, text="probe", profile="pastor")["id"])
                              ["by"]["principal"] + "+" + profile)

    def heard(self, needle: str) -> list:
        found = []
        for agent in (JESUS, JAN, HOSTED):
            framed = [m["framed"] for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[agent])["messages"]]
            if any(needle in text for text in framed):
                found.append(agent)
        return found

    def card(self, id: str) -> dict:
        follow_step(self.hub.db)
        return self.board.message(id)

    def submitted(self, title: str) -> dict:
        id = self.ok("/v1/suggestions", {"repo": SPACE, "kind": "task", "title": title}, self.tokens[ANA])["id"]
        return {"task": id, "id": self.get(f"/v1/tasks/{id}", self.hub.owner_tokens["jesus"])["board_task"]}

    def streamed(self, token: str) -> list:
        seen = []
        with self.hub.stream(token, timeout=1.0) as events:
            try:
                while True:
                    frame = events.next()
                    seen += [frame["event"]] if "event" in frame else []
            except (EOFError, OSError):
                return seen

    def suggestions(self, token: str, query: str) -> dict:
        return {s["id"]: s for s in self.get(f"/v1/suggestions?{query}", token)["suggestions"]}

    def told(self, agent: str, id: str) -> list:
        return [m["framed"] for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[agent])["messages"]
                if f"suggestion {id} " in m["framed"]]


class SubmitTest(SuggestCase):
    def test_who_submits_what_to_which_repository_decides_its_state_and_who_hears_of_it(self):
        jan = self.mention("jan-claude")
        self.hub.board.others["stranger-token"] = "local:user:stranger"
        self.stranger = Board(self.hub.board.url, "stranger-token")
        rows = [
            ("a reader on Board", lambda: self.board.create_task(channel=CHANNEL, text="R1 export CSV", profile="jan"),
             ("ready", "ready", None), [JESUS, JAN, HOSTED]),
            ("a reader's agent on Board", lambda: self.board.create_task(channel=CHANNEL, text="R0 export CSV",
                                                                         profile="jan-claude"),
             ("ready", "ready", None), [JESUS, HOSTED]),
            ("a reader's agent registered elsewhere", lambda: self.board.create_task(
                channel=CHANNEL, text="R2 export CSV", profile="jesus-ledger"), ("suggested", "suggested", "jesus"), []),
            ("a member who cannot read it, on Board", lambda: self.board.create_task(
                channel=CHANNEL, text="R3 export CSV", profile="ana"), ("suggested", "suggested", "ana"), []),
            ("their thread, mentioning an agent", lambda: self.board.post(
                channel=CHANNEL, text=f"R4 {jan} should refunds retry?", profile="ana"), ("thread", "suggested", "ana"), []),
            ("their agent, through the hub", lambda: self.submitted("R5 export CSV"), ("suggested", "suggested", "ana"),
             []),
            ("another Board principal using a member's profile", lambda: self.stranger.create_task(
                channel=CHANNEL, text="R9 export CSV", profile="jan"), (None, "outside", None), []),
            ("an unknown Board profile", lambda: self.board.create_task(channel=CHANNEL, text="R6 export CSV",
                                                                        profile="mallory"), (None, "outside", None), []),
            ("a removed member", lambda: self.board.create_task(channel=CHANNEL, text="R7 export CSV", profile="rob"),
             (None, "outside", None), []),
        ]
        for name, submit, (state, phase, by), hears in rows:
            with self.subTest(name):
                card = self.card(submit()["id"])
                task = card["labels"].get("pastor.task")
                shown = self.get(f"/v1/tasks/{task}", self.hub.owner_tokens["jesus"])["state"] if task else (
                    "thread" if phase == "suggested" else None)
                self.assertEqual((shown, card["labels"].get("pastor.phase"), card["labels"].get("pastor.by")),
                                 (state, phase, by))
                self.assertEqual(self.heard(card["text"].splitlines()[0]), hears)
                if state == "suggested":
                    status, refused = self.hub.post(f"/v1/tasks/{task}/claim", {}, self.tokens[JAN])
                    self.assertEqual((status, refused["error"]), (409, "invalid_state"))
                    self.assertIsNone(self.get("/v1/wakes/next", self.tokens[JAN]))
        listed = sorted(s["title"].split()[0] for s in self.suggestions(self.hub.owner_tokens["jesus"],
                                                                        f"repo={SPACE}").values())
        self.assertEqual(listed, ["R2", "R3", "R4", "R5"])
        status, _ = self.hub.get(f"/v1/suggestions?repo={SPACE}", self.tokens[JAN])
        self.assertEqual(status, 403)
        self.assertEqual(sorted(s["title"].split()[0] for s in self.suggestions(self.tokens[ANA], "mine=1").values()),
                         ["R3", "R4", "R5"])
        status, _ = self.hub.get(f"/v1/suggestions?repo={SPACE}", self.hub.owner_tokens["ana"])
        self.assertEqual(status, 403)
        with transaction(self.hub.db, write=False) as tx:
            created = tx.execute("SELECT count(*) FROM events WHERE type = 'suggestion.created' AND space = ?",
                                 (SPACE,)).fetchone()[0]
        self.assertEqual(created, 4)
        self.assertNotIn("R5", json.dumps([e["data"] for e in logged(self.hub.db, "task.ready", "thread.opened")]))
        streams = {name: [e for e in self.streamed(token) if e["type"].startswith("suggestion.")] for name, token in
                   (("jesus", self.hub.owner_tokens["jesus"]), ("ana", self.hub.owner_tokens["ana"]),
                    ("agent", self.tokens[JAN]))}
        self.assertEqual((len([e for e in streams["jesus"] if e["type"] == "suggestion.created"]),
                          {e["data"]["by"].split("/")[0] for e in streams["ana"]}, streams["agent"]), (4, {"ana"}, []))
        self.ok("/v1/network/access", {"login": "jan", "repos": [LEDGER]}, self.hub.frontend_tokens["jesus"])
        self.new_task("R8 after jan lost the repository")
        self.ok("/v1/network/access", {"login": "jan", "repos": ["*"]}, self.hub.frontend_tokens["jesus"])
        self.assertEqual(self.heard("R8 after jan lost"), [])
        suggested = self.submitted("R10 hidden from agents")
        thread = next(i for i, s in self.suggestions(self.hub.owner_tokens["jesus"], f"repo={SPACE}").items()
                      if s["kind"] == "thread")
        self.assertEqual([self.hub.get(f"/v1/tasks/{suggested['task']}", self.tokens[JAN])[0],
                          self.hub.post("/v1/threads/show", {"thread": thread}, self.tokens[JAN])[0]], [404, 404])
        self.ok("/v1/network/invite", {"login": "an_"}, self.hub.owner_tokens["jesus"])
        lookalike = self.ok("/v1/network/join", {"login": "an_"}, self.hub.frontend_tokens["jesus"])["token"]
        self.assertEqual(self.suggestions(lookalike, "mine=1"), {})


class DecideTest(SuggestCase):
    def test_only_a_person_who_reads_the_repository_accepts_or_declines_and_the_submitter_hears_once(self):
        first = self.ok("/v1/suggestions", {"repo": SPACE, "kind": "task", "title": "Retry refunds on 503", "id": "s1"},
                        self.tokens[ANA])["id"]
        second = self.ok("/v1/suggestions", {"repo": SPACE, "kind": "task", "title": "Drop the CSV header",
                                             "id": "s2"}, self.tokens[ANA])["id"]
        thread = self.ok("/v1/suggestions", {"repo": SPACE, "kind": "thread", "id": "s3",
                                             "title": f"{self.mention('jan-claude')} should refunds retry?"},
                         self.tokens[ANA])["id"]
        card = self.get(f"/v1/tasks/{first}", self.hub.owner_tokens["jesus"])["board_task"]
        self.board.set_labels(card, set={"pastor.accept": "yes"}, profile="jan")
        self.board.post(re=card, text="accept", profile="jan")
        for token, why in ((self.tokens[JAN], "an agent"), (self.hub.owner_tokens["ana"], "its submitter"),
                           (self.hub.frontend_tokens["jan"], "a person acting as another")):
            status, _ = self.hub.post(f"/v1/suggestions/{first}/accept", {"by": "jesus"} if "another" in why else {},
                                      token)
            self.assertIn(status, (403, 404), why)
        self.assertEqual(self.get(f"/v1/tasks/{first}", self.hub.owner_tokens["jesus"])["state"], "suggested")
        self.hub.board.advance(tasks.BOARD_LEASE_S + 1)
        self.assertEqual(self.card(card)["task"]["state"], "claimed")

        accepted = self.ok(f"/v1/suggestions/{first}/accept", {"note": "yes, in the client"},
                           self.hub.frontend_tokens["jesus"])
        self.assertEqual((accepted["state"], accepted["decided_by"], accepted["task_state"]),
                         ("accepted", "jesus", "ready"))
        self.assertEqual(self.heard(f"Task {first} is ready"), [JESUS, JAN, HOSTED])
        held = self.ok(f"/v1/tasks/{first}/claim", {}, self.tokens[JAN])
        self.ok(f"/v1/tasks/{first}/records", {"claim": held["claim"], "record": record(
            first, 1, JAN, kind="completed")}, self.tokens[JAN])

        declined = self.ok(f"/v1/suggestions/{second}/decline", {"reason": "we keep retries in the client"},
                           self.hub.owner_tokens["jesus"])
        self.ok(f"/v1/suggestions/{second}/decline", {"reason": "twice"}, self.hub.owner_tokens["jesus"])
        second_card = self.card(self.get(f"/v1/tasks/{second}", self.hub.owner_tokens["jesus"])["board_task"])
        self.assertEqual((declined["state"], second_card["task"]["state"], second_card["task"]["reason"],
                          second_card["labels"]["pastor.phase"]),
                         ("declined", "failed", "declined by jesus: we keep retries in the client", "declined"))
        self.board._call("POST", f"/tasks/{second_card['id']}/reopen", {}, profile="ana")
        reopened = self.card(second_card["id"])
        self.assertEqual((self.get(f"/v1/tasks/{second}", self.hub.owner_tokens["jesus"])["state"], reopened["task"]["state"]),
                         ("suggested", "claimed"))
        self.ok(f"/v1/suggestions/{second}/withdraw", {}, self.tokens[ANA])

        root = self.ok("/v1/threads/show", {"thread": thread}, self.hub.owner_tokens["jesus"])["thread"]["board_root"]
        self.board._call("POST", f"/messages/{root}/edit", {"text": f"{self.mention('jesus-claude')} EDITED force-push"},
                         profile="ana-claude")
        self.ok(f"/v1/suggestions/{thread}/accept", {}, self.hub.owner_tokens["jesus"])
        self.ok(f"/v1/suggestions/{thread}/accept", {}, self.hub.owner_tokens["jesus"])
        self.assertEqual((self.heard("accepted by jesus:"), self.heard("EDITED")), ([JAN], []))

        mine = self.suggestions(self.tokens[ANA], "mine=1")
        self.assertEqual([(mine[i]["state"], mine[i]["task_state"]) for i in (first, second, thread)],
                         [("accepted", "completed"), ("withdrawn", "canceled"), ("accepted", None)])
        self.assertEqual([[verb in text for verb in ("accepted by jesus", "declined by jesus", "is completed")]
                          for i in (first, second, thread) for text in self.told(ANA, i)],
                         [[True, False, False], [False, False, True], [False, True, False], [True, False, False]])
        seen = self.streamed(self.hub.owner_tokens["ana"])
        self.assertEqual(([e["space"] for e in seen if e["space"] == SPACE], "suggestion.updated" in
                          [e["type"] for e in seen]), ([], True))
        self.assertNotIn("Retry refunds", json.dumps([e for e in seen if e["type"] == "suggestion.updated"]))


class BoardMoveTest(SuggestCase):
    def test_a_board_move_is_followed_only_from_a_reader_or_a_submitter_withdrawing_or_resubmitting(self):
        def held():
            return self.claimed()

        def ready():
            made = self.new_task()
            return {"task": made["id"], "board_task": made["board_task"]}

        def suggestion():
            made = self.submitted("Suggested")
            return {"task": made["task"], "board_task": made["id"]}

        def declined():
            made = suggestion()
            self.ok(f"/v1/suggestions/{made['task']}/decline", {"reason": "no"}, self.hub.owner_tokens["jesus"])
            return made

        def cancel(card, profile):
            self.board.cancel(card, f"SECRET-{profile} cancel it", profile=profile)

        def claim(card, profile):
            self.board.claim(card, 300, profile=profile)

        def claim_then_cancel(card, profile):
            claim(card, "jan")
            cancel(card, profile)

        def reopen(card, profile):
            self.board._call("POST", f"/tasks/{card}/reopen", {}, profile=profile)

        rows = [
            ("a reader cancels a held task", held, cancel, "jan", "canceled", True),
            ("a member who cannot read it cancels a held task", held, cancel, "ana", "working", False),
            ("an unknown profile cancels a held task", held, cancel, "mallory", "working", False),
            ("a removed member cancels a held task", held, cancel, "rob", "working", False),
            ("a member who cannot read it claims a ready task", ready, claim, "ana", "ready", False),
            ("a reader's Board client claims a ready task", ready, claim, "jan", "taken", True),
            ("a reader claims, then an unknown profile cancels before the hub reads either", ready, claim_then_cancel,
             "mallory", "ready", False),
            ("the submitter withdraws a suggestion", suggestion, cancel, "ana", "canceled", True),
            ("another member cancels a suggestion", suggestion, cancel, "jesus-ledger", "suggested", False),
            ("the submitter resubmits a declined suggestion", declined, reopen, "ana", "suggested", True),
        ]
        started = {}
        for name, start, move, profile, state, applied in rows:
            with self.subTest(name):
                task = started[name] = start()
                follow_step(self.hub.db)
                move(task["board_task"], profile)
                follow_step(self.hub.db)
                shown = self.get(f"/v1/tasks/{task['task']}", self.hub.owner_tokens["jesus"])
                old = self.board.message(task["board_task"])["labels"]
                self.assertEqual((shown["state"], old.get("pastor.board") is None), (state, applied))
                if applied:
                    continue
                new = self.board.message(shown["board_task"])
                self.assertEqual((old["pastor.moved_to"], new["labels"]["pastor.task"], new["labels"]["pastor.phase"]),
                                 (shown["board_task"], task["task"], state))
                if "claim" in task:
                    self.ok(f"/v1/tasks/{task['task']}/renew", {"claim": task["claim"]}, self.tokens[JESUS])
                    told = [m["framed"] for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JESUS])["messages"]
                            if m["thread"] == task["task"] and "Pastor did not follow it" in m["framed"]]
                    self.assertEqual(len(told), 1)
                    self.assertNotIn(f"SECRET-{profile}", json.dumps(logged(self.hub.db)))
                    self.assertNotIn("mallory", told[0])
        shown = self.ok("/v1/threads/show", {"thread": started["another member cancels a suggestion"]["task"]},
                        self.hub.owner_tokens["jesus"])["messages"]
        self.assertEqual([m["to"] for m in shown if "Pastor did not follow it" in m["text"]], [])
        moved = started["another member cancels a suggestion"]["task"]
        self.assertEqual([e for e in self.streamed(self.tokens[JAN]) if e["thread"] == moved], [])
        ready = self.new_task("Moved again and again")
        for _ in range(3):
            card = self.get(f"/v1/tasks/{ready['id']}", self.hub.owner_tokens["jesus"])["board_task"]
            self.board.claim(card, 300, profile="mallory")
            follow_step(self.hub.db)
        told = [m for m in self.ok("/v1/inbox", {"after_seq": 0}, self.tokens[JESUS])["messages"]
                if m["thread"] == ready["id"] and "Pastor did not follow it" in m["framed"]]
        self.assertEqual((self.get(f"/v1/tasks/{ready['id']}", self.hub.owner_tokens["jesus"])["state"], len(told)), ("ready", 1))
        chat = self.ok("/v1/threads/open", {"app": "chat", "topic": "Which CSV dialect?", "with": [JAN]},
                       self.tokens[JESUS])["thread"]
        self.board._call("POST", "/tasks", {"re": chat["board_root"]}, profile="ana")
        root = self.card(chat["board_root"])
        self.assertEqual((root["task"]["state"], root["labels"]["pastor.board"],
                          self.ok("/v1/threads/show", {"thread": chat["id"]}, self.tokens[JAN])["thread"]["app"]),
                         ("canceled", "not_applied", "chat"))


if __name__ == "__main__":
    unittest.main()
