import importlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from pastor.hub.db import MIGRATIONS, load_migrations, open_db, transaction
from pastor.platform import PastorError

CHARTS = [
    ("agents", "presence", "pastor.hub.registry.presence"),
    ("receipts", "state", "pastor.hub.delivery.receipts"),
    ("decisions", "phase", "pastor.hub.decisions.engine"),
    ("task_parts", "status", "pastor.hub.tasks.parts"),
    ("conflicts", "state", "pastor.hub.conflicts.detector"),
    ("escalations", "state", "pastor.hub.board.escalations"),
]
CONFLICT = ("INSERT INTO conflicts(id, space, file, symbol, severity, first_party, second_party, hold_until_ms, "
            "opened_ms, updated_ms) VALUES (?, 's', 'f.py', 'refund', 'breaking', 'jesus/codex#1', 'jan/claude-code#1', 0, 0, 0)")
WAKE = "INSERT INTO wakes(agent, thread, next_at_ms, created_ms) VALUES ('jan/claude-code#1', 't', 0, 0)"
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
    tx.execute("INSERT INTO task_parts(id, task, ordinal, goal, done_means, created_ms, updated_ms) "
               "VALUES ('p0', 't', 0, 'g', 'd', 0, 0), ('p1', 't', 1, 'g', 'd', 0, 0)")
    tx.execute(CONFLICT, ("c",))
    tx.execute("INSERT INTO escalations(id, space, owner, decision, destination, question, asked_ms) "
               "VALUES ('e', 's', 'jesus', 'd', 'slack', 'q', 0)")


def set_state(table, column, state):
    if table == "task_parts":
        held = state in ("claimed", "working", "blocked")
        return ("UPDATE task_parts SET status = ?, holder = ?, claim_hash = ?, deadline_ms = ?",
                (state, "jesus/codex#1" if held else None, "h" if held else None, 1 if held else None))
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
            "an open part has no holder": ("UPDATE task_parts SET holder = 'jesus/codex#1'", ()),
            "a held part has its holder, claim hash and deadline": (
                "UPDATE task_parts SET status = 'claimed', holder = 'jesus/codex#1'", ()),
            "needs point to an earlier part": ("INSERT INTO part_needs(task, part, needs) VALUES ('t', 0, 1)", ()),
            "needs stay inside one task": ("INSERT INTO part_needs(task, part, needs) VALUES ('other', 1, 0)", ()),
            "one open conflict per symbol": (CONFLICT, ("c2",)),
            "conflict parties are frozen": ("UPDATE conflicts SET second_party = 'jesus'", ()),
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

    def test_a_resolved_conflict_frees_its_symbol(self):
        self.seeded()
        with transaction(self.db) as tx:
            tx.execute("UPDATE conflicts SET state = ?", ("resolved",))
            tx.execute(CONFLICT, ("c2",))

    def test_one_pending_wake_per_agent_and_thread_whose_attempts_never_drop(self):
        self.seeded()
        with transaction(self.db) as tx:
            tx.execute(WAKE)
            tx.execute("UPDATE wakes SET attempts = 2")
        self.refused(WAKE)
        self.refused("UPDATE wakes SET attempts = 1")
        with transaction(self.db) as tx:
            tx.execute("UPDATE wakes SET outcome = 'sent', done_ms = 1")
            tx.execute(WAKE)


if __name__ == "__main__":
    unittest.main()
