import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from contract.platform import PastorError, log_event

MIGRATION_FILE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def _statements(sql: str) -> List[str]:
    statements, pending = [], ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ""
    rest = "\n".join(line for line in pending.splitlines() if not line.strip().startswith("--")).strip()
    if rest:
        raise ValueError(f"unterminated SQL statement: {rest[:80]}")
    return statements


def load_migrations(folder: Path) -> Tuple[Tuple[str, List[str]], ...]:
    files = sorted(p for p in folder.iterdir() if p.suffix == ".sql")
    numbers = []
    for path in files:
        match = MIGRATION_FILE.match(path.name)
        if not match:
            raise ValueError(f"migration {path.name} must be named NNNN_lowercase_name.sql")
        numbers.append(int(match.group(1)))
    if numbers != list(range(1, len(files) + 1)):
        raise ValueError(f"migrations must be numbered 1..{len(files)} with no gap or repeat, got {numbers}")
    return tuple((path.name, _statements(path.read_text(encoding="utf-8"))) for path in files)


MIGRATIONS = load_migrations(Path(__file__).with_name("migrations"))


class Tx(sqlite3.Connection):
    database: "Database"
    after_commit: List[Callable[[], None]]
    board_pending: Dict[str, Any]
    draining: bool
    readonly: bool
    network_memo: Optional[Dict[Any, Any]]


class Database:
    def __init__(self, path: str):
        self.path = path
        self.board = None
        self.board_schemas: Set[str] = set()
        self.board_principal: Optional[str] = None
        self.network_memo: Tuple[Optional[int], Dict[Any, Any]] = (None, {})

    def connect(self) -> Tx:
        try:
            tx = sqlite3.connect(self.path, timeout=15, isolation_level=None, factory=Tx)
        except sqlite3.Error as exc:
            raise PastorError("database_error", f"cannot open {self.path}: {exc}") from exc
        tx.row_factory = sqlite3.Row
        tx.execute("PRAGMA foreign_keys = ON")
        tx.database = self
        tx.after_commit = []
        tx.board_pending = {}
        tx.draining = False
        tx.readonly = False
        tx.network_memo = None
        return tx


def open_db(path: str) -> Database:
    if str(path) in ("", ":memory:"):
        raise PastorError("invalid_input", "the hub needs a SQLite file path", "Pass --db PATH or set PASTOR_DB.")
    db = Database(os.path.abspath(path))
    try:
        os.makedirs(os.path.dirname(db.path), exist_ok=True)
    except OSError as exc:
        raise PastorError("database_error", f"cannot create the folder of {db.path}: {exc.strerror}",
                          "Pass --db with a path in a folder this user can write.") from exc
    tx = db.connect()
    try:
        tx.execute("PRAGMA journal_mode = WAL")
        if tx.execute("PRAGMA user_version").fetchone()[0] != len(MIGRATIONS):
            tx.execute("BEGIN IMMEDIATE")
            version = tx.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= len(MIGRATIONS):
                tx.rollback()
                raise PastorError("schema_version", f"{db.path} is at schema {version}, newer than this code "
                                  f"({len(MIGRATIONS)})", "Run the hub from a checkout at least as new as the database.")
            for _name, statements in MIGRATIONS[version:]:
                for statement in statements:
                    tx.execute(statement)
            tx.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
            tx.commit()
    finally:
        tx.close()
    return db


@contextmanager
def transaction(db: Database, write: bool = True) -> Iterator[Tx]:
    tx = db.connect()
    tx.readonly = not write
    try:
        tx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield tx
        tx.commit()
    except sqlite3.IntegrityError as exc:
        if tx.in_transaction:
            tx.rollback()
        raise PastorError("invalid_state", f"the change breaks a store rule: {exc}",
                          "Read the current state and retry with a change the rules allow.") from exc
    except sqlite3.Error as exc:
        if tx.in_transaction:
            tx.rollback()
        raise PastorError("database_error", f"database error: {exc}", "Retry shortly; the hub database is busy.") from exc
    except BaseException:
        if tx.in_transaction:
            tx.rollback()
        raise
    finally:
        tx.close()
    for callback in tx.after_commit:
        try:
            callback()
        except Exception as exc:
            log_event("db.after_commit_failed", error=repr(exc))
