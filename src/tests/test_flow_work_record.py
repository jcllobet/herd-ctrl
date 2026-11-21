import unittest

from contract.platform import PastorError
from contract.records import check_work_record, diff_sha256
from tests.task_support import JAN, JESUS, TaskHubCase, record


def _big_diff(size: int) -> str:
    head = "diff --git a/data.csv b/data.csv\n--- a/data.csv\n+++ b/data.csv\n@@ -0,0 +1 @@\n"
    return head + "".join(f"+row {i},{'x' * 40}\n" for i in range(size // 48))


class RecordShapeTest(unittest.TestCase):
    def test_a_diff_that_does_not_match_its_hash_is_refused(self):
        with self.assertRaises(PastorError) as caught:
            check_work_record(record("t_1", 1, diff_sha256=diff_sha256("other")))
        self.assertTrue(caught.exception.message.startswith("$.diff_sha256"))

    def test_more_than_200_files_is_refused(self):
        files = [{"path": f"f{i}", "change": "added", "added": 1, "removed": 0, "binary": False} for i in range(201)]
        with self.assertRaises(PastorError):
            check_work_record(record("t_1", 1, files=files))


class RecordFlowTest(TaskHubCase):
    def test_a_check_in_without_a_record_is_refused(self):
        held = self.claimed()
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"]},
                                     self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (409, "record_required"))
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])["record_seq"], 0)

    def test_a_pause_without_a_saved_record_is_refused(self):
        held = self.claimed()
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/pause", {"claim": held["claim"], "reason": "stopped",
                                                                          "record_seq": 1}, self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (409, "record_required"))

    def test_an_oversize_record_is_refused_at_the_hub(self):
        held = self.claimed()
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/records",
                                     {"claim": held["claim"], "record": record(held["task"], 1, diff=_big_diff(40 * 1024))},
                                     self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (400, "invalid_input"))
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"], [])

    def test_seq_grows_by_one(self):
        held = self.claimed()
        status, body = self.hub.post(f"/v1/tasks/{held['task']}/records",
                                     {"claim": held["claim"], "record": record(held["task"], 2)}, self.tokens[JESUS])
        self.assertEqual((status, body.get("error")), (400, "invalid_input"))
        self.assertIn("$.record.seq", body["message"])

    def test_a_check_in_posts_its_record_as_a_block_that_another_agent_reads(self):
        held = self.claimed()
        posted = self.ok(f"/v1/tasks/{held['task']}/records",
                         {"claim": held["claim"], "record": record(held["task"], 1)}, self.tokens[JESUS])
        self.assertEqual(posted["record"]["seq"], 1)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual(records, [record(held["task"], 1, at_ms=records[0]["at_ms"])])
        reply = next(m for m in self.board.read_thread(held["board_task"])["replies"]
                     if m["id"] == posted["record"]["board_message"])
        self.assertEqual([(b["schema"], b["version"]) for b in reply["blocks"]], [("pastor.work_record", 1)])
        self.assertEqual(reply["labels"]["pastor.task"], held["task"])
        self.assertEqual(reply["blocks"][0]["data"]["diff_sha256"], diff_sha256(record(held["task"], 1)["diff"]))

    def test_a_record_larger_than_a_board_message_keeps_its_full_diff_in_an_attachment(self):
        held = self.claimed()
        diff = _big_diff(20 * 1024)
        self.ok(f"/v1/tasks/{held['task']}/records",
                {"claim": held["claim"], "record": record(held["task"], 1, diff=diff)}, self.tokens[JESUS])
        reply = self.board.read_thread(held["board_task"])["replies"][-1]
        self.assertTrue(reply["blocks"][0]["data"]["diff_truncated"])
        self.assertEqual(len(reply["attachments"]), 1)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual(records[0]["diff"], diff)

    def test_completion_takes_a_completed_record_and_completes_the_board_task(self):
        held = self.claimed()
        done = self.ok(f"/v1/tasks/{held['task']}/records",
                       {"claim": held["claim"], "record": record(held["task"], 1, kind="completed"),
                        "result": "pushed a1b2c3"}, self.tokens[JESUS])
        self.assertEqual((done["task"]["state"], done["task"]["result"]), ("completed", "pushed a1b2c3"))
        self.assertEqual(self.board.message(held["board_task"])["task"]["state"], "completed")


if __name__ == "__main__":
    unittest.main()
