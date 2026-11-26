import os
import tempfile
import threading
import time
import unittest

from hub.db import open_db, transaction
from hub.events import append, stream
from contract.platform import PastorError, fake_clock
from tests.support import with_board


class EventLogTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = open_db(os.path.join(self.folder.name, "hub.sqlite3"))
        with_board(self, self.db)
        self.stop = threading.Event()

    def tearDown(self):
        self.stop.set()
        self.folder.cleanup()

    def append(self, n=1, space="a", type="agent.presence"):
        with transaction(self.db) as tx:
            return [append(tx, space=space, type=type, actor="jan/claude-code#1", data={"n": i}) for i in range(n)]

    def take(self, space, after, count, ping_s=30.0):
        items = stream(self.db, space, after, ping_s=ping_s, stop=self.stop, visible=lambda tx, batch: batch)
        return [next(items) for _ in range(count)]

    def test_ids_only_grow_even_when_the_clock_stands_still_or_goes_back(self):
        with fake_clock(1_795_238_900_000) as clock:
            ids = [e["id"] for e in self.append(20)]
            clock.advance(-3_600_000)
            ids += [e["id"] for e in self.append(3)]
        self.assertEqual(ids, sorted(set(ids)))

    def test_an_event_exists_only_if_its_transaction_commits(self):
        with self.assertRaises(RuntimeError), transaction(self.db) as tx:
            append(tx, space="a", type="agent.presence", actor="hub", data={})
            raise RuntimeError("the change failed")
        kept = self.append()
        self.assertEqual(self.take("a", None, 1), kept)

    def test_events_cannot_be_changed_or_deleted(self):
        self.append()
        for sql in ("UPDATE events SET type = 'agent.left'", "DELETE FROM events"):
            with self.subTest(sql=sql), self.assertRaises(PastorError) as caught, transaction(self.db) as tx:
                tx.execute(sql)
            self.assertEqual(caught.exception.code, "invalid_state")

    def test_append_refuses_an_event_the_contract_does_not_define(self):
        with self.assertRaises(ValueError), transaction(self.db) as tx:
            append(tx, space="a", type="agent.vanished", actor="hub", data={})

    def test_a_resumed_stream_repeats_nothing_and_skips_nothing(self):
        events = self.append(5)
        self.assertEqual(self.take("a", None, 5), events)
        self.assertEqual(self.take("a", events[2]["id"], 2), events[3:])

    def test_a_cursor_the_hub_never_issued_replays_from_the_start(self):
        events = self.append(2)
        self.assertEqual(self.take("a", "01JDMOCK000058", 2), events)

    def test_a_stream_reads_one_space_or_every_space(self):
        first, second = self.append(space="a")[0], self.append(space="b")[0]
        self.assertEqual(self.take("b", None, 1), [second])
        self.assertEqual(self.take(None, None, 2), [first, second])

    def test_a_new_event_wakes_the_stream_at_commit_not_at_the_next_ping(self):
        items = stream(self.db, "a", None, ping_s=30.0, stop=self.stop, visible=lambda tx, batch: batch)
        arrived = []
        reader = threading.Thread(target=lambda: arrived.append((next(items), time.monotonic())), daemon=True)
        reader.start()
        time.sleep(0.2)
        committed = time.monotonic()
        event = self.append()[0]
        reader.join(2)
        self.assertEqual(arrived[0][0], event)
        self.assertLess(arrived[0][1] - committed, 0.25)

    def test_a_quiet_stream_pings(self):
        self.assertEqual(self.take("a", None, 2, ping_s=0.05), [None, None])


if __name__ == "__main__":
    unittest.main()
