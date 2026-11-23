import importlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from hub.db import MIGRATIONS, load_migrations, open_db, transaction
from contract.platform import PastorError

CHARTS = [
    ("agents", "presence", "hub.registry.presence"),
    ("receipts", "state", "hub.delivery.receipts"),
    ("decisions", "phase", "hub.decisions.engine"),
    ("tasks", "state", "hub.board.chart"),
    ("intents", "state", "hub.intents.chart"),
]
INTENT = ("INSERT INTO intents(id, space, file, region, task, holder, note, state, since_ms, updated_ms) "
          "VALUES (?, 's', 'f.py', 'refund', 't', 'jesus/codex#1', 'x', 'held', 0, 0)")
WAKE = "INSERT INTO webhook_posts(agent, thread, next_at_ms, created_ms) VALUES ('jan/claude-code#1', 't', 0, 0)"
REPORT = "INSERT INTO reports(id, record, owner, kind, task, text, created_ms) VALUES (?, 'r', 'jan', 'plan', 't', 'x', 0)"


def seed(tx):
    for agent, role, space in (("jesus", "owner", None), ("jesus/codex#1", "agent", "s"), ("jan/claude-code#1", "agent", "s")):
        tx.execute("INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms) "
                   "VALUES (?, ?, ?, ?, '{}', ?, 0, 0)", (agent, agent.split("/")[0], space, role, "hash-" + agent))
    tx.execute("INSERT INTO threads(id, space, app, topic, opened_by, created_ms) VALUES ('t', 's', 'task', 'x', 'jesus', 0)")
    tx.execute("INSERT INTO messages(id, space, thread, seq, sender, act, urgency, sent_ms, body) "
               "VALUES ('m', 's', 't', 1, 'jesus/codex#1', 'ask', 'normal', 0, '{}')")
    tx.execute("INSERT INTO receipts(message, recipient, updated_ms) VALUES ('m', 'jan/claude-code#1', 0)")
    tx.execute("INSERT INTO decisions(id, thread, question, mode, mode_set_by, per_party_messages, rounds, deadline_ms, "
               "opened_ms, updated_ms) VALUES ('d', 't', 'q', 'peers', 'default', 3, 2, 0, 0, 0)")
    tx.execute("INSERT INTO decision_records(id, decision, decided_by, provisional, plan, at_ms) "
               "VALUES ('r', 'd', 'parties', 0, '[]', 0)")
    tx.execute("INSERT INTO tasks(id, space, board_task, title, state, created_ms, updated_ms) "
               "VALUES ('t', 's', '7', 'x', 'ready', 0, 0)")
    tx.execute(INTENT, ("i",))


def set_state(table, column, state):
    if table == "tasks":
        running, stopped = state in ("working", "checkin"), state in ("paused", "offered")
        return ("UPDATE tasks SET state = ?, controller = ?, paused_by = ?, paused_reason = ?",
                (state, "jesus/codex#1" if running else None, "jesus/codex#1" if stopped else None,
                 "lease_lapsed" if stopped else None))
    if table == "intents":
        return "UPDATE intents SET state = ?, landed_commit = ?", (state, "9f" * 20 if state == "released" else None)
    if table == "decisions":
        return ("UPDATE decisions SET phase = ?, mode = ?",
                (state, state.split(".")[1] if state.startswith("resolving.") else "peers"))
    return (f"UPDATE {table} SET {column} = ?", (state,))


class DbTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "hub.sqlite3")
        self.db = open_db(self.path)

    def tearDown(self):
        self.folder.cleanup()

    def seeded(self):
        with transaction(self.db) as tx:
            seed(tx)

    def refused(self, sql, params=()):
        with self.assertRaises(PastorError) as caught, transaction(self.db) as tx:
            tx.execute(sql, params)
        self.assertEqual(caught.exception.code, "invalid_state")

    def test_migrations_run_once_and_keep_data(self):
        self.seeded()
        reopened = open_db(self.path)
        with transaction(reopened, write=False) as tx:
            self.assertEqual(tx.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS))
            self.assertEqual(tx.execute("SELECT count(*) FROM agents").fetchone()[0], 3)
            self.assertEqual(tx.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_a_database_newer_than_the_code_is_refused(self):
        with closing(sqlite3.connect(self.path)) as raw:
            raw.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
        with self.assertRaises(PastorError) as caught:
            open_db(self.path)
        self.assertEqual(caught.exception.code, "schema_version")

    def test_migration_files_are_numbered_with_no_gap_or_repeat(self):
        for names in (["0001_a.sql", "0001_b.sql"], ["0001_a.sql", "0003_b.sql"], ["1_a.sql"]):
            with self.subTest(names=names), tempfile.TemporaryDirectory() as folder:
                for name in names:
                    Path(folder, name).write_text("CREATE TABLE x (a);\n")
                with self.assertRaises(ValueError):
                    load_migrations(Path(folder))

    def test_a_failed_transaction_leaves_nothing_and_skips_after_commit(self):
        ran = []
        with self.assertRaises(RuntimeError), transaction(self.db) as tx:
            seed(tx)
            tx.after_commit.append(lambda: ran.append(True))
            raise RuntimeError("handler failed")
        with transaction(self.db, write=False) as tx:
            self.assertEqual(tx.execute("SELECT count(*) FROM agents").fetchone()[0], 0)
        self.assertEqual(ran, [])

    def test_after_commit_runs_once_the_change_is_visible(self):
        seen = []

        def count():
            with transaction(self.db, write=False) as reader:
                seen.append(reader.execute("SELECT count(*) FROM agents").fetchone()[0])

        with transaction(self.db) as tx:
            seed(tx)
            tx.after_commit.append(count)
        self.assertEqual(seen, [3])

    def test_charted_columns_hold_exactly_their_chart_states(self):
        self.seeded()
        for table, column, module in CHARTS:
            for state in importlib.import_module(module).STATES:
                with self.subTest(table=table, state=state), transaction(self.db) as tx:
                    tx.execute(*set_state(table, column, state))
            with self.subTest(table=table, state="not_a_state"):
                self.refused(*set_state(table, column, "not_a_state"))

    def test_store_rules_hold_in_the_schema(self):
        self.seeded()
        rules = {
            "a ready task has no controller": ("UPDATE tasks SET controller = 'jesus/codex#1'", ()),
            "a working task has its controller": ("UPDATE tasks SET state = 'working'", ()),
            "a paused task says who paused it and why": (
                "UPDATE tasks SET state = 'paused', paused_by = 'jesus/codex#1'", ()),
            "a pause reason is one of the known ones": (
                "UPDATE tasks SET state = 'paused', paused_by = 'jesus/codex#1', paused_reason = 'bored'", ()),
            "one task per board task": ("INSERT INTO tasks(id, space, board_task, title, state, created_ms, "
                                        "updated_ms) VALUES ('t2', 's', '7', 'x', 'ready', 0, 0)", ()),
            "one live holder per region": (INTENT, ("i2",)),
            "a released intent names its commit": ("UPDATE intents SET state = 'released'", ()),
            "one record per decision": ("INSERT INTO decision_records(id, decision, decided_by, provisional, plan, at_ms) "
                                        "VALUES ('r2', 'd', 'rule', 1, '[]', 0)", ()),
            "a token belongs to one agent": ("UPDATE agents SET token_hash = 'same'", ()),
            "agents live in a space": ("UPDATE agents SET space = NULL WHERE role = 'agent'", ()),
            "a resolving phase matches the mode": ("UPDATE decisions SET phase = 'resolving.debate'", ()),
            "a report is written once per record, owner and kind": (REPORT, ("a2",)),
        }
        with transaction(self.db) as tx:
            tx.execute(REPORT, ("a1",))
        for rule, (sql, params) in rules.items():
            with self.subTest(rule=rule):
                self.refused(sql, params)

    def test_a_released_intent_frees_its_region(self):
        self.seeded()
        with transaction(self.db) as tx:
            tx.execute("UPDATE intents SET state = 'released', landed_commit = ?", ("9f" * 20,))
            tx.execute(INTENT, ("i2",))

    def test_one_pending_wake_per_agent_and_thread_whose_attempts_never_drop(self):
        self.seeded()
        with transaction(self.db) as tx:
            tx.execute(WAKE)
            tx.execute("UPDATE webhook_posts SET attempts = 2")
        self.refused(WAKE)
        self.refused("UPDATE webhook_posts SET attempts = 1")
        with transaction(self.db) as tx:
            tx.execute("UPDATE webhook_posts SET outcome = 'sent', done_ms = 1")
            tx.execute(WAKE)


if __name__ == "__main__":
    unittest.main()
