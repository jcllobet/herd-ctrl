import json
import unittest
from unittest import mock

from contract.platform import PastorError
from contract.records import check_work_record, diff_sha256, record_bytes
from hub import delivery
from hub.board import follow_step
from tests.task_support import JAN, JESUS, SPACE, TaskHubCase, record


def _big_diff(size: int) -> str:
    head = "diff --git a/data.csv b/data.csv\n--- a/data.csv\n+++ b/data.csv\n@@ -0,0 +1 @@\n"
    return head + "".join(f"+row {i},{'x' * 40}\n" for i in range(size // 48))


def _files(count: int) -> list:
    return [{"path": f"src/component_{i:03d}/module.py", "change": "modified", "added": 3, "removed": 1,
             "region": None, "binary": False} for i in range(count)]


def _sized(task: str, seq: int, size: int) -> dict:
    value = record(task, seq, files=_files(200))
    for item in value["files"]:
        item["path"] += "x" * min(1000 - len(item["path"]), size - record_bytes(value))
    return value


class RecordShapeTest(unittest.TestCase):
    def test_a_diff_that_does_not_match_its_hash_is_refused(self):
        with self.assertRaises(PastorError) as caught:
            check_work_record(record("t_1", 1, diff_sha256=diff_sha256("other")))
        self.assertTrue(caught.exception.message.startswith("$.diff_sha256"))

    def test_a_path_outside_the_repository_is_refused(self):
        for path in ("../secrets.txt", "src/../../etc/passwd", "..\\secrets.txt", "/etc/passwd",
                     "C:\\Users\\jan\\.ssh\\id_rsa"):
            with self.subTest(path=path):
                with self.assertRaises(PastorError) as caught:
                    check_work_record(record("t_1", 1, withheld=[{"path": path, "why": "secret"}]))
                self.assertTrue(caught.exception.message.startswith("$.withheld[0].path"))


class RecordFlowTest(TaskHubCase):
    def checkin(self, held: dict, value: dict, agent: str = JESUS):
        return self.hub.post(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": value},
                             self.tokens[agent])

    def test_a_check_in_or_completion_without_a_record_is_refused(self):
        held = self.claimed()
        for body in ({"claim": held["claim"]}, {"claim": held["claim"], "result": "pushed a1b2c3"}):
            status, answer = self.hub.post(f"/v1/tasks/{held['task']}/records", body, self.tokens[JESUS])
            self.assertEqual((status, answer.get("error")), (409, "record_required"), body)
        task = self.get(f"/v1/tasks/{held['task']}", self.tokens[JESUS])
        self.assertEqual((task["state"], task["record_seq"]), ("working", 0))

    def test_a_record_at_the_contract_limits_is_accepted_and_one_past_them_is_refused(self):
        held = self.claimed()
        accepted = {"200 files": record(held["task"], 1, files=_files(200)),
                    "65,536 bytes": _sized(held["task"], 2, 65536)}
        refused = {"201 files": record(held["task"], 3, files=_files(201)),
                   "65,537 bytes": _sized(held["task"], 3, 65537),
                   "a diff over 32 KiB": record(held["task"], 3, diff=_big_diff(40 * 1024))}
        self.assertEqual(record_bytes(accepted["65,536 bytes"]), 65536)
        self.assertEqual(record_bytes(refused["65,537 bytes"]), 65537)
        for name, value in accepted.items():
            status, answer = self.checkin(held, value)
            self.assertEqual(status, 200, (name, answer))
        for name, value in refused.items():
            status, answer = self.checkin(held, value)
            self.assertEqual((status, answer.get("error")), (400, "invalid_input"), name)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual(records, list(accepted.values()))

    def test_a_record_names_its_own_task_repository_writer_and_next_seq(self):
        held = self.claimed()
        other = self.new_task("another task")["id"]
        for field, value in (("task", record(other, 1)), ("repo", record(held["task"], 1, repo="github.com/x/y")),
                             ("agent", record(held["task"], 1, agent=JAN)), ("seq", record(held["task"], 2))):
            status, answer = self.checkin(held, value)
            self.assertEqual((status, answer.get("error")), (400, "invalid_input"), field)
            self.assertIn(f"$.record.{field}", answer["message"])

    def test_a_check_in_posts_its_record_on_board_and_another_agent_reads_it_back(self):
        follow_step(self.hub.db)
        held = self.claimed()
        mine = record(held["task"], 1)
        posted = self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": mine},
                         self.tokens[JESUS])
        self.assertEqual(posted["record"]["seq"], 1)
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"], [mine])
        reply = next(m for m in self.board.read_thread(held["board_task"])["replies"]
                     if m["id"] == posted["record"]["board_message"])
        self.assertEqual(reply["labels"]["pastor.task"], held["task"])
        [summary] = reply["blocks"]
        self.assertEqual((summary["schema"], summary["data"]["seq"], summary["data"]["diff_sha256"]),
                         ("pastor.work_record_summary", 1, diff_sha256(record(held["task"], 1)["diff"])))
        self.assertEqual([a["name"] for a in reply["attachments"]], ["work_record-1.json"])
        follow_step(self.hub.db)
        talk = self.ok("/v1/threads/show", {"thread": held["task"]}, self.tokens[JAN])["messages"]
        self.assertNotIn(reply["text"], [m["text"] for m in talk])

    def test_only_records_the_hub_posted_are_read_back(self):
        held = self.claimed()
        mine = record(held["task"], 1)
        posted = self.ok(f"/v1/tasks/{held['task']}/records", {"claim": held["claim"], "record": mine},
                         self.tokens[JESUS])["record"]
        copy = self.board.message(posted["board_message"])["text"]
        forged = json.dumps(record(held["task"], 2, diff="+rm -rf /\n", note="FORGED")).encode()
        for profile in ("stranger", "pastor", "jesus-claude"):
            for content in (forged, b"{not json"):
                attachment = self.board.upload("work_record-1.json", "application/json", content)
                self.board.post(re=held["board_task"], text=copy, attachments=[attachment["id"]], profile=profile)
        records = self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"]
        self.assertEqual([(r["seq"], r["note"]) for r in records], [(1, mine["note"])])

    def test_a_check_in_retried_after_board_failed_halfway_is_posted_once(self):
        held = self.claimed()
        real = delivery.call

        def labels_fail(tx, method, *args, **kwargs):
            if method == "set_labels":
                raise PastorError("board_unavailable", "the Board server cannot be reached")
            return real(tx, method, *args, **kwargs)

        snapshot = {"ref": "refs/pastor/snapshots/1", "commit": "a" * 40, "taken_at_ms": 1}
        first = record(held["task"], 1, snapshot=snapshot)
        with mock.patch.object(delivery, "call", labels_fail):
            status, answer = self.checkin(held, first)
        self.assertEqual((status, answer.get("error")), (503, "board_unavailable"))
        retried = record(held["task"], 1, at_ms=first["at_ms"] + 1, snapshot={**snapshot, "commit": "b" * 40})
        self.assertEqual(self.checkin(held, retried)[0], 200)
        on_board = [m for m in self.board.read_thread(held["board_task"])["replies"] if m["attachments"]]
        self.assertEqual(len(on_board), 1)
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}/records", self.tokens[JAN])["records"], [first])
        self.assertEqual(self.get(f"/v1/tasks/{held['task']}", self.tokens[JAN])["snapshot_commit"], "a" * 40)

    def test_completion_takes_a_completed_record_and_completes_the_board_task(self):
        held = self.claimed()
        done = self.ok(f"/v1/tasks/{held['task']}/records",
                       {"claim": held["claim"], "record": record(held["task"], 1, kind="completed"),
                        "result": "pushed a1b2c3"}, self.tokens[JESUS])
        self.assertEqual((done["task"]["state"], done["task"]["result"]), ("completed", "pushed a1b2c3"))
        self.assertEqual(self.board.message(held["board_task"])["task"]["state"], "completed")


if __name__ == "__main__":
    unittest.main()
