import secrets
import sqlite3
import time
from contextlib import contextmanager
from hashlib import sha256


DEFAULT_LEASE_SECONDS = 15 * 60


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

REQUEST_TABLE = """CREATE TABLE human_requests (
    note_id INTEGER PRIMARY KEY REFERENCES notes(id),
    answer_note_id INTEGER UNIQUE REFERENCES notes(id),
    destination TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_notify_ms INTEGER NOT NULL DEFAULT 0,
    notified_ms INTEGER
)"""

REQUESTS = """SELECT r.note_id AS id, n.task_id, n.author AS worker, n.text AS question,
                     r.destination, r.attempts AS notification_attempts, r.notified_ms
              FROM human_requests r JOIN notes n ON n.id = r.note_id
              WHERE r.answer_note_id IS NULL"""

ACTOR_TYPES = ("agent", "human", "automation")

TASK_VIEW = """CREATE VIEW board_tasks AS
        SELECT t.id, t.instruction,
               CASE WHEN t.state = 'open' AND EXISTS (
                   SELECT 1 FROM notes n JOIN human_requests r ON r.note_id = n.id
                   WHERE n.task_id = t.id AND r.answer_note_id IS NULL
               ) THEN 'waiting_for_human' ELSE t.state END AS state,
               t.worker, t.deadline_ms, t.result{target} FROM tasks t"""

MIGRATIONS = (
    SCHEMA,
    (REQUEST_TABLE, """CREATE INDEX pending_deliveries ON human_requests(destination, next_notify_ms, note_id)
                       WHERE answer_note_id IS NULL AND notified_ms IS NULL"""),
    ("UPDATE tasks SET state = 'open' WHERE state = 'waiting_for_human'",
     TASK_VIEW.format(target="")),
    ("""ALTER TABLE notes ADD COLUMN actor_type TEXT
        CHECK(actor_type IN ('human','agent','automation'))""",
     "ALTER TABLE notes ADD COLUMN via TEXT CHECK(via IN ('cli','api','t3'))",
     """CREATE TRIGGER require_note_actor BEFORE INSERT ON notes WHEN NEW.actor_type IS NULL
        BEGIN SELECT RAISE(ABORT, 'new notes require an actor type'); END"""),
    ("ALTER TABLE tasks ADD COLUMN target TEXT",
     "CREATE INDEX targeted_tasks ON tasks(target) WHERE target IS NOT NULL",
     "DROP VIEW board_tasks",
     TASK_VIEW.format(target=", t.target"),
     """CREATE TABLE wakes (
          id INTEGER PRIMARY KEY,
          task_id INTEGER NOT NULL REFERENCES tasks(id),
          queued_ms INTEGER NOT NULL,
          retry_ms INTEGER NOT NULL DEFAULT 0,
          delivered_ms INTEGER,
          claimed_ms INTEGER
     )""",
     "CREATE UNIQUE INDEX pending_wake ON wakes(task_id) WHERE claimed_ms IS NULL",
     "CREATE INDEX wake_history ON wakes(task_id, id)"),
    ("CREATE TABLE task_keys(key TEXT PRIMARY KEY, task INTEGER UNIQUE NOT NULL REFERENCES tasks(id))",
     "ALTER TABLE notes ADD COLUMN github_user_id INTEGER"),
)

READY = """
    (t.state = 'open' OR (t.state = 'running' AND t.deadline_ms <= :now))
    AND NOT EXISTS (
        SELECT 1 FROM needs n JOIN tasks p ON p.id = n.prerequisite_id
        WHERE n.task_id = t.id AND p.state <> 'done'
    )
"""
LIVE_CLAIM = "id = ? AND state = 'running' AND claim_hash = ? AND deadline_ms > ?"


class Board:
    def __init__(self, db, principal=None):
        if str(db) in ("", ":memory:"):
            raise BoardError("invalid_input", "taskboard requires a SQLite file path")
        self.db = db
        self.principal = principal

    @contextmanager
    def connection(self):
        """Open the board and apply missing schema migrations under one write lock."""
        db = sqlite3.connect(self.db, timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if db.execute("PRAGMA user_version").fetchone()[0] != len(MIGRATIONS):
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if not 0 <= version <= len(MIGRATIONS):
                    raise BoardError("schema_version", "unsupported taskboard database version")
                for migration in MIGRATIONS[version:]:
                    for statement in migration:
                        db.execute(statement)
                db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
                db.commit()
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self, write=True):
        """Yield a connection and commit on normal exit or roll back on error.

        With write=True, acquire the SQLite write lock before reading any task.
        With write=False, defer locking until the first database access.
        """
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    def _note(self, db, task, author, text, actor_type, via):
        """Insert a typed history entry and return its ID inside the caller's transaction."""
        if actor_type not in ACTOR_TYPES:
            raise BoardError("invalid_input", "a new note requires an actor type",
                             "Use --as human, --as agent --name NAME, or --as automation --name NAME.")
        if author is None and actor_type == "human":
            author = "operator"
        required_text(author, "name")
        if via not in ("cli", "api", "t3"):
            raise BoardError("invalid_input", "via must be cli, api, or t3")
        return db.execute("INSERT INTO notes(task_id, at_ms, author, text, actor_type, via, github_user_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (task, now_ms(), author, text, actor_type, via, int(self.principal["sub"]) if self.principal else None)).lastrowid

    def _public_task(self, db, row):
        task = dict(row)
        if task["state"] == "waiting_for_human":
            task["request"] = dict(db.execute(REQUESTS + " AND n.task_id = ?", (task["id"],)).fetchone())
        return task

    def _task(self, db, task):
        row = db.execute("SELECT * FROM board_tasks WHERE id = ?",
                         (positive_integer(task, "task"),)).fetchone()
        if row is None:
            raise BoardError("not_found", f"task {task} does not exist",
                             "Run taskboard list --json on the same board to find the task ID.")
        return self._public_task(db, row)

    def _claim_owner(self, db, task, claim):
        """Return the live claim's worker while the caller holds the SQLite write lock."""
        positive_integer(task, "task")
        row = db.execute(f"SELECT worker FROM tasks WHERE {LIVE_CLAIM}",
                         (task, token_hash(claim), now_ms())).fetchone()
        if row is None:
            self._task(db, task)
            raise BoardError("claim_lost", f"claim on task {task} is invalid or expired",
                             f"Stop this attempt. Run taskboard show {task} --json on the same board.")
        if self.principal and self.principal["kind"] != "bridge" and row["worker"] != self.principal["worker"]:
            raise BoardError("forbidden", "this lease belongs to another worker")
        return row["worker"]

    def add(self, instruction, needs=(), target=None, key=None):
        """Create a task from instruction and return its public fields, including its ID.

        needs is a list or tuple of existing prerequisite IDs. Duplicate IDs
        count once. target reserves the task for a named worker on every attempt.
        A repeated key returns the original task if its creation arguments match.
        """
        required_text(instruction, "instruction")
        if not isinstance(needs, (list, tuple)):
            raise BoardError("invalid_input", "needs must be a list of task IDs")
        if target is not None:
            required_text(target, "target worker")
        prerequisites = sorted({positive_integer(value, "prerequisite") for value in needs})
        if key is not None:
            required_text(key, "key")
        with self.transaction() as db:
            if key is not None:
                found = db.execute("SELECT task FROM task_keys WHERE key = ?", (key,)).fetchone()
                if found:
                    original = self._task(db, found["task"])
                    deps = [r[0] for r in db.execute("SELECT prerequisite_id FROM needs WHERE task_id = ? "
                                                     "ORDER BY prerequisite_id", (found["task"],))]
                    if (instruction, target, prerequisites) != (original["instruction"], original["target"], deps):
                        raise BoardError("invalid_state", "creation key already identifies a different task")
                    return original
            for prerequisite in prerequisites:
                self._task(db, prerequisite)
            task = db.execute("INSERT INTO tasks(instruction, target) VALUES (?, ?)", (instruction, target)).lastrowid
            if key is not None:
                db.execute("INSERT INTO task_keys VALUES (?, ?)", (key, task))
            db.executemany("INSERT INTO needs VALUES (?, ?)", [(task, p) for p in prerequisites])
            return self._task(db, task)

    def list(self, ready=False, waiting=False):
        """Return task dictionaries in ID order, each with a computed ready flag.

        With ready=True, all prerequisites must be done and the task must be
        open or have an expired lease. An expired lease can therefore make a
        running task ready to claim.
        """
        if type(ready) is not bool or type(waiting) is not bool or (ready and waiting):
            raise BoardError("invalid_input", "ready and waiting must be boolean; select at most one")
        condition = "WHERE ready" if ready else ""
        if waiting:
            condition = "WHERE state = 'waiting_for_human'"
        with self.transaction(write=False) as db:
            rows = db.execute(
                f"SELECT * FROM (SELECT t.*, ({READY}) AS ready FROM board_tasks t) "
                f"{condition} ORDER BY id", {"now": now_ms()}
            )
            return [{**self._public_task(db, row), "ready": bool(row["ready"])} for row in rows]

    def _history(self, db, task):
        """Read prerequisites and chronological notes within the caller's task snapshot."""
        needs = [dict(p) for p in db.execute(
            """SELECT p.id, p.instruction, p.state FROM needs n
               JOIN board_tasks p ON p.id = n.prerequisite_id WHERE n.task_id = ? ORDER BY p.id""",
            (task,),
        )]
        notes = []
        for note in db.execute(
            """SELECT n.at_ms, n.author, n.text, coalesce(n.actor_type, 'unspecified') AS actor_type,
                      n.via, n.github_user_id, q.note_id AS question, a.note_id AS answer
               FROM notes n LEFT JOIN human_requests q ON q.note_id = n.id
               LEFT JOIN human_requests a ON a.answer_note_id = n.id
               WHERE n.task_id = ? ORDER BY n.id""", (task,),
        ):
            entry = {key: note[key] for key in ("at_ms", "author", "text", "actor_type", "via")}
            if note["github_user_id"] is not None:
                entry["github_user_id"] = note["github_user_id"]
            if note["question"] or note["answer"]:
                entry.update(kind="question" if note["question"] else "answer",
                             request_id=note["question"] or note["answer"])
            notes.append(entry)
        return {"needs": needs, "notes": notes}

    def snapshot(self):
        """Return every task in ID order with prerequisite IDs and notes, read in one transaction.

        This is list() plus each task's history, for viewers that render the whole board.
        """
        with self.transaction(write=False) as db:
            rows = db.execute(f"SELECT t.*, ({READY}) AS ready FROM board_tasks t ORDER BY id", {"now": now_ms()})
            tasks = []
            for row in rows.fetchall():
                history = self._history(db, row["id"])
                tasks.append({**self._public_task(db, row), "ready": bool(row["ready"]),
                              "needs": [need["id"] for need in history["needs"]], "notes": history["notes"]})
            return tasks

    def show(self, task):
        """Return one snapshot for task by ID, including readiness, prerequisites
        with their current states, and notes in insertion order.
        """
        with self.transaction(write=False) as db:
            row = self._task(db, task)
            row["ready"] = bool(db.execute(
                f"SELECT ({READY}) FROM board_tasks t WHERE t.id = :id", {"id": task, "now": now_ms()}
            ).fetchone()[0])
            if row["target"] is not None:
                wake = db.execute("SELECT id, queued_ms, delivered_ms, claimed_ms FROM wakes "
                                  "WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task,)).fetchone()
                row["wake"] = dict(wake) if wake else None
            return {**row, **self._history(db, task)}

    def claim(self, worker, lease=DEFAULT_LEASE_SECONDS, via="api", wake=None, addressed_only=False, task=None):
        """Atomically claim one eligible task for the named worker.

        addressed_only skips shared tasks and returns the history needed to start work.
        A wake ID restricts the claim to that pending dispatch and its target.
        Supply a task ID to claim only that row, or omit it to take the oldest match.
        lease is the lifetime in seconds. Return None if no task matches, otherwise
        return the task with its fresh claim token and deadline_ms (Unix milliseconds).
        """
        required_text(worker, "worker")
        if task is not None:
            positive_integer(task, "task")
        if type(addressed_only) is not bool:
            raise BoardError("invalid_input", "addressed_only must be boolean")
        target = "t.target = :worker" if addressed_only else "(t.target IS NULL OR t.target = :worker)"
        if wake is not None:
            positive_integer(wake, "wake")
        lifetime = lease_ms(lease)
        with self.transaction() as db:
            now = now_ms()
            row = db.execute(
                f"""SELECT t.id FROM board_tasks t WHERE {READY}
                    AND (:task IS NULL OR t.id = :task)
                    AND {target}
                    AND (:wake IS NULL OR EXISTS (
                        SELECT 1 FROM wakes w WHERE w.id = :wake AND w.task_id = t.id
                        AND w.claimed_ms IS NULL AND t.target = :worker))
                    ORDER BY t.id LIMIT 1""", {"now": now, "task": task, "worker": worker, "wake": wake}
            ).fetchone()
            if row is None:
                return None
            task = row["id"]
            token = "tb_" + secrets.token_urlsafe(32)
            db.execute(
                """UPDATE tasks SET state = 'running', worker = ?, claim_hash = ?, deadline_ms = ?
                   WHERE id = ?""", (worker, token_hash(token), now + lifetime, task)
            )
            db.execute("UPDATE wakes SET claimed_ms = ? WHERE task_id = ? AND claimed_ms IS NULL",
                       (now, task))
            self._note(db, task, worker, "Claimed task.", "agent", via)
            assignment = self._task(db, task)
            if addressed_only:
                assignment.update(self._history(db, task))
            return {**assignment, "claim": token}

    def renew(self, task, claim, lease=DEFAULT_LEASE_SECONDS):
        """Renew task by ID using its current claim token and return the updated task.

        lease is measured in seconds from now. Keep the later of the existing
        and requested deadlines. An expired or replaced claim raises claim_lost.
        """
        lifetime = lease_ms(lease)
        with self.transaction() as db:
            self._claim_owner(db, task, claim)
            db.execute("UPDATE tasks SET deadline_ms = max(deadline_ms, ?) WHERE id = ?",
                       (now_ms() + lifetime, task))
            return self._task(db, task)

    def note(self, task, text, author=None, claim=None, actor_type=None, via="api"):
        """Append text to a task by ID and return the task summary.

        Without a claim, declare actor_type and a name for agents or automation.
        A live claim credits its worker as the agent. Use show(task) to read the history.
        """
        required_text(text, "text")
        with self.transaction() as db:
            row = self._task(db, task)
            if claim is not None:
                author = self._claim_owner(db, task, claim)
                if actor_type not in (None, "agent"):
                    raise BoardError("invalid_input", "a worker claim identifies an agent")
                actor_type = "agent"
            self._note(db, task, author, text, actor_type, via)
            return row

    def _release(self, db, task, claim, state, result=None):
        """End the claimed attempt within the caller's transaction and return the worker for its note."""
        worker = self._claim_owner(db, task, claim)
        db.execute("""UPDATE tasks SET state = ?, result = ?, worker = NULL, claim_hash = NULL,
                      deadline_ms = NULL WHERE id = ?""", (state, result, task))
        return worker

    def _settle(self, task, claim, state, result, via):
        required_text(result, "result")
        with self.transaction() as db:
            worker = self._release(db, task, claim, state, result)
            self._note(db, task, worker, f"{state.capitalize()}: {result}", "agent", via)
            return self._task(db, task)

    def done(self, task, claim, result, via="api"):
        return self._settle(task, claim, "done", result, via)

    def fail(self, task, claim, reason, via="api"):
        return self._settle(task, claim, "failed", reason, via)

    def ask(self, task, claim, question, session=None, via="api"):
        """Pause a live attempt and return the task with its outstanding request ID.

        The question note, notification record, and release of claim are atomic.
        The task stays ineligible until an operator answers that specific request.
        """
        required_text(question, "question")
        destination = "slack" if session is None else "session:" + required_text(session, "session")
        with self.transaction() as db:
            worker = self._release(db, task, claim, "open")
            note = self._note(db, task, worker, question, "agent", via)
            db.execute("INSERT INTO human_requests(note_id, destination) VALUES (?, ?)", (note, destination))
            return self._task(db, task)

    def answer(self, request, text, author=None, actor_type=None, via="api"):
        """Answer a specific pending request and return its newly open task.

        request is the question note ID returned by ask. Matching this ID keeps
        delayed or duplicated replies from reopening a later request on the task.
        """
        positive_integer(request, "request")
        required_text(text, "text")
        with self.transaction() as db:
            row = db.execute(REQUESTS + " AND r.note_id = ?", (request,)).fetchone()
            if row is None:
                raise BoardError("invalid_state", f"no pending human-input request {request}",
                                 "Run taskboard list --waiting to see outstanding requests.")
            task = row["task_id"]
            note = self._note(db, task, author, text, actor_type, via)
            db.execute("UPDATE human_requests SET answer_note_id = ? WHERE note_id = ?", (note, request))
            return self._task(db, task)

    def queue_wakes(self):
        """Persist one wake per ready, addressed task. Repeated scans and server restarts are safe."""
        with self.connection() as db:
            db.execute(f"""INSERT INTO wakes(task_id, queued_ms)
                           SELECT t.id, :now FROM board_tasks t WHERE t.target IS NOT NULL
                           AND {READY} AND NOT EXISTS (
                               SELECT 1 FROM wakes w WHERE w.task_id = t.id AND w.claimed_ms IS NULL
                           )""", {"now": now_ms()})

    def next_wake(self, destination):
        """Reserve one ready wake for this listener, with a minute to send it and acknowledge."""
        required_text(destination, "agent")
        with self.transaction() as db:
            now = now_ms()
            row = db.execute(f"""SELECT w.id, w.task_id FROM wakes w
                                 JOIN board_tasks t ON t.id = w.task_id
                                 WHERE t.target = :agent AND w.claimed_ms IS NULL
                                 AND w.retry_ms <= :now AND {READY}
                                 ORDER BY w.retry_ms, w.id LIMIT 1""",
                             {"agent": destination, "now": now}).fetchone()
            if row is None:
                return None
            db.execute("UPDATE wakes SET retry_ms = ? WHERE id = ?", (now + 60_000, row["id"]))
            return dict(row)

    def ack_wake(self, request, destination):
        """Record the listener's acceptance. Retry after fifteen minutes if the wake is unclaimed."""
        positive_integer(request, "wake")
        required_text(destination, "agent")
        now = now_ms()
        with self.connection() as db:
            updated = db.execute("""UPDATE wakes SET delivered_ms = coalesce(delivered_ms, ?), retry_ms = ?
                                    WHERE id = ? AND retry_ms > 0 AND task_id IN (
                                        SELECT id FROM tasks WHERE target = ?)""",
                                 (now, now + 900_000, request, destination))
            if not updated.rowcount:
                raise BoardError("invalid_state", "no matching wake delivery")

    def next_notification(self, destination):
        """Reserve one unanswered question for delivery, or return None.

        Readers can poll without taking a write lock on an empty queue. A
        conditional update gives one sender 60 seconds to acknowledge delivery
        before another can retry, including after a sender restart.
        """
        required_text(destination, "destination")
        now = now_ms()
        with self.connection() as db:
            row = db.execute(
                REQUESTS + " AND r.destination = ? AND r.notified_ms IS NULL AND r.next_notify_ms <= ? "
                "ORDER BY r.next_notify_ms, r.note_id LIMIT 1", (destination, now),
            ).fetchone()
            if row is None:
                return None
            reserved = db.execute(
                "UPDATE human_requests SET next_notify_ms = ?, attempts = attempts + 1 "
                "WHERE note_id = ? AND answer_note_id IS NULL AND notified_ms IS NULL AND next_notify_ms <= ?",
                (now + 60_000, row["id"], now),
            )
            if reserved.rowcount:
                return {**row, "notification_attempts": row["notification_attempts"] + 1}
            return None

    def ack_notification(self, request, destination):
        """Record successful delivery without changing whether a human has answered."""
        positive_integer(request, "request")
        required_text(destination, "destination")
        with self.connection() as db:
            updated = db.execute(
                "UPDATE human_requests SET notified_ms = coalesce(notified_ms, ?) "
                "WHERE note_id = ? AND destination = ? AND attempts > 0",
                (now_ms(), request, destination),
            )
            if not updated.rowcount:
                raise BoardError("invalid_state", "no matching notification delivery")

    def reopen(self, task, author=None, actor_type=None, via="api"):
        """Reopen a done or failed task by ID and return it with its result cleared.

        Every direct dependent must still be open. Prior outcomes remain in
        the task's notes alongside the new entry recording the retry.
        """
        with self.transaction() as db:
            row = self._task(db, task)
            if row["state"] not in ("done", "failed"):
                raise BoardError("invalid_state", "only done or failed tasks can be reopened",
                                 f"Run taskboard show {task} --json to inspect its current state.")
            started = db.execute(
                """SELECT d.id FROM needs n JOIN board_tasks d ON d.id = n.task_id
                   WHERE n.prerequisite_id = ? AND d.state <> 'open' LIMIT 1""", (task,)
            ).fetchone()
            if started:
                raise BoardError("invalid_state", f"dependent task {started['id']} has started",
                                 f"Run taskboard show {started['id']} --json to inspect the dependent.")
            db.execute("UPDATE tasks SET state = 'open', result = NULL WHERE id = ?", (task,))
            self._note(db, task, author, "Reopened task.", actor_type, via)
            return self._task(db, task)
