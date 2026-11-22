from urllib.parse import quote

from hub.watcher import watch_tick
from tests.test_presence import JAN, JESUS, PresenceCase

REDELIVER_S, TTL_S = 15 * 60, 60 * 60


class WakeTest(PresenceCase):
    def wake_for(self, agent):
        status, wake = self.hub.get(f"/v1/wakes/next?agent={quote(agent)}", self.tokens[agent])
        self.assertEqual(status, 200, wake)
        return wake

    def act(self, agent, wake, verb):
        return self.hub.post(f"/v1/wakes/{wake['wake']}/{verb}", {}, self.tokens[agent])

    def notices(self, kind):
        return [e for e in self.events("message.sent")
                if any(d["value"].get("notice") == kind for d in e.get("data") or [])]

    def test_a_wake_delivered_twice_is_claimed_once(self):
        message = self.send(JESUS)["message"]
        wake = self.wake_for(JESUS)
        self.assertEqual((wake["reason"], wake["message"]), ("message", message["id"]))
        for _ in range(2):
            self.assertEqual(self.act(JESUS, wake, "ack")[0], 200)
        self.assertEqual(self.act(JAN, wake, "ack")[0], 404)
        self.assertEqual(self.hub.get(f"/v1/wakes/next?agent={quote(JESUS)}", self.tokens[JAN])[0], 403)
        status, won = self.act(JESUS, wake, "claim")
        self.assertEqual((status, won["state"], won["deliveries"]), (200, "claimed", 2))
        status, lost = self.act(JESUS, wake, "claim")
        self.assertEqual((status, lost["error"]), (409, "claim_lost"))
        self.assertEqual(self.act(JAN, wake, "claim")[0], 404)

    def test_the_watcher_redelivers_an_unclaimed_wake_then_expires_it_telling_the_owner_once(self):
        self.send(JESUS)
        wake = self.wake_for(JESUS)
        self.act(JESUS, wake, "ack")
        self.clock.advance((REDELIVER_S + 1) * 1000)
        watch_tick(self.hub.db)
        self.assertEqual(self.wake_for(JESUS)["wake"], wake["wake"])
        self.act(JESUS, wake, "ack")
        self.clock.advance(TTL_S * 1000)
        status, refused = self.act(JESUS, wake, "claim")
        self.assertEqual((status, refused), (200, None))
        watch_tick(self.hub.db)
        watch_tick(self.hub.db)
        told = self.notices("wake_expired")
        self.assertEqual([(n["to"], n["data"][0]["value"]["wake"]) for n in told],
                         [([{"kind": "owner", "id": "jesus"}], wake["wake"])])
