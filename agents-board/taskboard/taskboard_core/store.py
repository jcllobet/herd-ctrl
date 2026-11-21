import secrets
import sqlite3
import time
from contextlib import contextmanager
from hashlib import sha256


class BoardError(Exception):
    def __init__(self, code, message, hint=None):
        super().__init__(message)
        self.code = code
        self.hint = hint

    def as_dict(self):
        payload = {"error": self.code, "message": str(self)}
        if self.hint:
            payload["hint"] = self.hint
        return payload


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise BoardError("invalid_input", f"{field} must be nonempty text")
    return value


def positive_integer(value, field):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise BoardError("invalid_input", f"{field} must be a positive integer")
    return value


def lease_ms(seconds):
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise BoardError("invalid_input", "lease must be 1 to 86400 seconds")
    return seconds * 1000


def token_hash(token):
    return sha256(required_text(token, "claim").encode()).hexdigest()


def now_ms():
    return time.time_ns() // 1_000_000


SCHEMA = (
    """CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        instruction TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','running','done','failed')),
        worker TEXT,
        claim_hash TEXT,
        deadline_ms INTEGER,
        result TEXT,
        CHECK ((state = 'running' AND worker IS NOT NULL AND claim_hash IS NOT NULL
                AND deadline_ms IS NOT NULL)
            OR (state <> 'running' AND worker IS NULL AND claim_hash IS NULL
                AND deadline_ms IS NULL))
    )""",
    """CREATE TABLE needs (
        task_id INTEGER NOT NULL REFERENCES tasks(id),
        prerequisite_id INTEGER NOT NULL REFERENCES tasks(id),
        PRIMARY KEY(task_id, prerequisite_id),
        CHECK(prerequisite_id < task_id)
    )""",
    """CREATE TABLE notes (
        id INTEGER PRIMARY KEY,
        task_id INTEGER NOT NULL REFERENCES tasks(id),
        at_ms INTEGER NOT NULL,
        author TEXT NOT NULL,
        text TEXT NOT NULL
    )""",
    "CREATE INDEX notes_by_task ON notes(task_id, id)",
    "CREATE INDEX dependents ON needs(prerequisite_id, task_id)",
)

READY = """
    (t.state = 'open' OR (t.state = 'running' AND t.deadline_ms <= :now))
    AND NOT EXISTS (
        SELECT 1 FROM needs n JOIN tasks p ON p.id = n.prerequisite_id
        WHERE n.task_id = t.id AND p.state <> 'done'
    )
"""
PUBLIC = "t.id, t.instruction, t.state, t.worker, t.deadline_ms, t.result"
LIVE_CLAIM = "id = ? AND state = 'running' AND claim_hash = ? AND deadline_ms > ?"


class Board:
    def __init__(self, db):
        if str(db) in ("", ":memory:"):
            raise BoardError("invalid_input", "taskboard requires a SQLite file path")
        self.db = db

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.db, timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    for statement in SCHEMA:
                        db.execute(statement)
                    db.execute("PRAGMA user_version = 1")
                db.commit()
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise BoardError("schema_version", "unsupported taskboard database version")
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self, write=True):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    def _note(self, db, task, author, text):
        db.execute("INSERT INTO notes(task_id, at_ms, author, text) VALUES (?, ?, ?, ?)",
                   (task, now_ms(), author, text))

    def _task(self, db, task):
        row = db.execute(f"SELECT {PUBLIC} FROM tasks t WHERE id = ?",
                         (positive_integer(task, "task"),)).fetchone()
        if row is None:
            raise BoardError("not_found", f"task {task} does not exist",
                             "Run taskboard list --json on the same board to find the task ID.")
        return dict(row)

    def _check_write(self, cursor, task):
        if cursor.rowcount != 1:
            raise BoardError("claim_lost", f"claim on task {task} is invalid or expired",
                             f"Stop this attempt. Run taskboard show {task} --json on the same board.")

    def add(self, instruction, needs=()):
        required_text(instruction, "instruction")
        if not isinstance(needs, (list, tuple)):
            raise BoardError("invalid_input", "needs must be a list of task IDs")
        prerequisites = sorted({positive_integer(value, "prerequisite") for value in needs})
        with self.transaction() as db:
            for prerequisite in prerequisites:
                self._task(db, prerequisite)
            task = db.execute("INSERT INTO tasks(instruction) VALUES (?)", (instruction,)).lastrowid
            db.executemany("INSERT INTO needs VALUES (?, ?)", [(task, p) for p in prerequisites])
            return self._task(db, task)

    def list(self, ready=False):
        if type(ready) is not bool:
            raise BoardError("invalid_input", "ready must be true or false")
        condition = "WHERE ready" if ready else ""
        with self.transaction(write=False) as db:
            rows = db.execute(
                f"SELECT * FROM (SELECT {PUBLIC}, ({READY}) AS ready FROM tasks t) "
                f"{condition} ORDER BY id", {"now": now_ms()}
            )
            return [{**row, "ready": bool(row["ready"])} for row in rows]

    def show(self, task):
        with self.transaction(write=False) as db:
            row = self._task(db, task)
            row["needs"] = [dict(p) for p in db.execute(
                """SELECT p.id, p.instruction, p.state FROM needs n
                   JOIN tasks p ON p.id = n.prerequisite_id WHERE n.task_id = ? ORDER BY p.id""",
                (task,),
            )]
            row["ready"] = bool(db.execute(
                f"SELECT ({READY}) FROM tasks t WHERE t.id = :id", {"id": task, "now": now_ms()}
            ).fetchone()[0])
            row["notes"] = [dict(n) for n in db.execute(
                "SELECT at_ms, author, text FROM notes WHERE task_id = ? ORDER BY id", (task,)
            )]
            return row

    def claim(self, worker, lease=300):
        required_text(worker, "worker")
        lifetime = lease_ms(lease)
        with self.transaction() as db:
            now = now_ms()
            row = db.execute(
                f"SELECT t.id FROM tasks t WHERE {READY} ORDER BY t.id LIMIT 1", {"now": now}
            ).fetchone()
            if row is None:
                return None
            task = row["id"]
            token = secrets.token_urlsafe(32)
            db.execute(
                """UPDATE tasks SET state = 'running', worker = ?, claim_hash = ?, deadline_ms = ?
                   WHERE id = ?""", (worker, token_hash(token), now + lifetime, task)
            )
            self._note(db, task, worker, "Claimed task.")
            return {**self._task(db, task), "claim": token}

    def renew(self, task, claim, lease=300):
        lifetime = lease_ms(lease)
        with self.transaction() as db:
            self._task(db, task)
            now = now_ms()
            updated = db.execute(
                f"UPDATE tasks SET deadline_ms = max(deadline_ms, ?) WHERE {LIVE_CLAIM}",
                (now + lifetime, task, token_hash(claim), now),
            )
            self._check_write(updated, task)
            return self._task(db, task)

    def note(self, task, text, author="operator", claim=None):
        required_text(text, "text")
        required_text(author, "author")
        with self.transaction() as db:
            row = self._task(db, task)
            if claim is None:
                self._note(db, task, author, text)
            else:
                now = now_ms()
                inserted = db.execute(
                    "INSERT INTO notes(task_id, at_ms, author, text) "
                    f"SELECT id, ?, worker, ? FROM tasks WHERE {LIVE_CLAIM}",
                    (now, text, task, token_hash(claim), now),
                )
                self._check_write(inserted, task)
            return row

    def _settle(self, task, claim, state, result):
        required_text(result, "result")
        with self.transaction() as db:
            worker = self._task(db, task)["worker"]
            updated = db.execute(
                "UPDATE tasks SET state = ?, result = ?, worker = NULL, "
                f"claim_hash = NULL, deadline_ms = NULL WHERE {LIVE_CLAIM}",
                (state, result, task, token_hash(claim), now_ms()),
            )
            self._check_write(updated, task)
            self._note(db, task, worker, f"{state.capitalize()}: {result}")
            return self._task(db, task)

    def done(self, task, claim, result):
        return self._settle(task, claim, "done", result)

    def fail(self, task, claim, reason):
        return self._settle(task, claim, "failed", reason)

    def reopen(self, task):
        with self.transaction() as db:
            row = self._task(db, task)
            if row["state"] not in ("done", "failed"):
                raise BoardError("invalid_state", "only done or failed tasks can be reopened",
                                 f"Run taskboard show {task} --json to inspect its current state.")
            started = db.execute(
                """SELECT d.id FROM needs n JOIN tasks d ON d.id = n.task_id
                   WHERE n.prerequisite_id = ? AND d.state <> 'open' LIMIT 1""", (task,)
            ).fetchone()
            if started:
                raise BoardError("invalid_state", f"dependent task {started['id']} has started",
                                 f"Run taskboard show {started['id']} --json to inspect the dependent.")
            db.execute("UPDATE tasks SET state = 'open', result = NULL WHERE id = ?", (task,))
            self._note(db, task, "operator", "Reopened task.")
            return self._task(db, task)
