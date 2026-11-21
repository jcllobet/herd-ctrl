import re
import unittest

from contract.platform import PastorError, fake_clock, load_config, new_id, now_ms

ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


class ClockTest(unittest.TestCase):
    def test_fake_clock_drives_now_ms_until_the_block_ends(self):
        with fake_clock(1_000) as clock:
            self.assertEqual(now_ms(), 1_000)
            clock.advance(180_000)
            self.assertEqual(now_ms(), 181_000)
        self.assertGreater(now_ms(), 1_700_000_000_000)

    def test_fake_clocks_nest(self):
        with fake_clock(5):
            with fake_clock(9):
                self.assertEqual(now_ms(), 9)
            self.assertEqual(now_ms(), 5)


class IdTest(unittest.TestCase):
    def test_ids_are_ulids_that_sort_by_time(self):
        with fake_clock(1_795_238_900_000) as clock:
            first = new_id()
            clock.advance(1)
            second = new_id("t_")
        self.assertRegex(first, ULID)
        self.assertTrue(second.startswith("t_"))
        self.assertLess(first, second[2:])

    def test_ids_grow_when_the_clock_stands_still_or_goes_back(self):
        with fake_clock(2_000_000_000_000) as clock:
            ids = [new_id() for _ in range(50)]
            clock.advance(-60_000)
            ids += [new_id() for _ in range(5)]
        self.assertEqual(ids, sorted(set(ids)))

    def test_an_id_made_after_another_sorts_after_it(self):
        far_future = "7" + "0" * 9 + "Z" * 16
        self.assertGreater(new_id(after=far_future), far_future)


class ErrorTest(unittest.TestCase):
    def test_an_error_carries_code_message_and_hint(self):
        self.assertEqual(PastorError("claim_lost", "stale claim", "Claim again.").as_dict(),
                         {"error": "claim_lost", "message": "stale claim", "hint": "Claim again."})
        self.assertEqual(PastorError("not_found", "no such part").as_dict()["hint"], None)


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        config = load_config({})
        self.assertEqual((config.bind, config.port, config.owners), ("127.0.0.1", 8787, ("jesus", "jan")))

    def test_render_port_and_owner_list(self):
        config = load_config({"PORT": "10000", "PASTOR_OWNERS": "ana, bo"})
        self.assertEqual((config.port, config.owners), (10000, ("ana", "bo")))

    def test_a_bad_port_or_owner_name_is_invalid_input(self):
        for env in ({"PASTOR_PORT": "http"}, {"PASTOR_PORT": "70000"}, {"PASTOR_OWNERS": "Jesús"}, {"PASTOR_OWNERS": ","},
                    {"PASTOR_OWNERS": "jesus,hub"}):
            with self.subTest(env=env), self.assertRaises(PastorError) as caught:
                load_config(env)
            self.assertEqual(caught.exception.code, "invalid_input")


if __name__ == "__main__":
    unittest.main()
