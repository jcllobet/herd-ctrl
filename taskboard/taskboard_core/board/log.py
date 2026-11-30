from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS log (
  idx INTEGER PRIMARY KEY,
  type TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  message INTEGER,
  channel TEXT,
  snapshot TEXT,
  before TEXT
);
CREATE INDEX IF NOT EXISTS log_message ON log(message, idx);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL,
  root INTEGER NOT NULL,
  last_at INTEGER NOT NULL,
  doc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_channel ON messages(channel, id);
CREATE INDEX IF NOT EXISTS messages_root ON messages(root, id);
CREATE TABLE IF NOT EXISTS threads (
  root INTEGER PRIMARY KEY,
  channel TEXT NOT NULL,
  active INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS threads_channel ON threads(channel, active);
CREATE INDEX IF NOT EXISTS threads_active ON threads(active);
CREATE TABLE IF NOT EXISTS channels (
  path TEXT PRIMARY KEY,
  last_index INTEGER NOT NULL,
  messages INTEGER NOT NULL,
  threads INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS actors (id TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS posts (actor TEXT NOT NULL, client_id TEXT NOT NULL, message INTEGER NOT NULL,
                                  PRIMARY KEY (actor, client_id));
CREATE TABLE IF NOT EXISTS batches (actor TEXT NOT NULL, client_id TEXT NOT NULL, request TEXT NOT NULL,
                                    roots TEXT NOT NULL, PRIMARY KEY (actor, client_id));
CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, principal TEXT NOT NULL, kind TEXT NOT NULL,
                                   handle TEXT NOT NULL, name TEXT NOT NULL, avatar TEXT,
                                   can TEXT NOT NULL, expires TEXT);
"""


def now_iso() -> str:
    """Milliseconds in UTC with a Z, as Board's views write times."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Log:
    """The board's one log, and the tables folded from it, in one SQLite file.

    Every write is one transaction under `lock`: its events take the next log indexes, and the
    tables change with them, so a read after a write always sees it. `changed` wakes long-polls.
    """

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.local = threading.local()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)

    @property
    def db(self) -> sqlite3.Connection:
        """This thread's connection: a write's open transaction is never visible to another thread's reads."""
        conn = getattr(self.local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            self.local.conn = conn
        return conn

    def head(self) -> int:
        row = self.db.execute("SELECT COALESCE(MAX(idx), 0) FROM log").fetchone()
        return row[0]

    def append(self, kind: str, payload: dict, message: Optional[dict] = None,
               before: Optional[dict] = None, created: Optional[str] = None) -> Tuple[int, str]:
        """Add one event; the caller holds `lock` and has its transaction open."""
        created = created or now_iso()
        cur = self.db.execute(
            "INSERT INTO log(type, payload, created_at, message, channel, snapshot, before) VALUES (?,?,?,?,?,?,?)",
            (kind, json.dumps(payload), created,
             message["id"] if message else None, message["channel"] if message else payload.get("channel"),
             None, json.dumps(before) if before else None))
        return cur.lastrowid, created

    def snapshot(self, idx: int, message: dict) -> None:
        self.db.execute("UPDATE log SET snapshot=?, message=?, channel=? WHERE idx=?",
                        (json.dumps(message), message["id"], message["channel"], idx))

    def message(self, mid: int) -> Optional[dict]:
        row = self.db.execute("SELECT doc FROM messages WHERE id=?", (mid,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, message: dict) -> None:
        root = message["re"] if message["re"] is not None else message["id"]
        self.db.execute(
            "INSERT INTO messages(id, channel, root, last_at, doc) VALUES (?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET doc=excluded.doc",
            (message["id"], message["channel"], root, message["id"], json.dumps(message)))

    def replies(self, root: int) -> List[dict]:
        rows = self.db.execute("SELECT doc FROM messages WHERE root=? AND id<>? ORDER BY id", (root, root))
        return [json.loads(r[0]) for r in rows]

    def touch_thread(self, root: int, channel: str, active: int) -> None:
        self.db.execute("INSERT INTO threads(root, channel, active) VALUES (?,?,?) "
                        "ON CONFLICT(root) DO UPDATE SET active=excluded.active", (root, channel, active))

    def touch_channel(self, path: str, idx: int, message: bool, thread: bool) -> None:
        self.db.execute(
            "INSERT INTO channels(path, last_index, messages, threads) VALUES (?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET last_index=MAX(last_index, excluded.last_index), "
            "messages=messages+excluded.messages, threads=threads+excluded.threads",
            (path, idx, int(message), int(thread)))

    def events(self, after: int, limit: int = 500) -> List[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM log WHERE idx>? ORDER BY idx LIMIT ?", (after, limit)))

    def events_before(self, head: int, limit: int) -> List[sqlite3.Row]:
        rows = self.db.execute("SELECT * FROM log WHERE idx<=? ORDER BY idx DESC LIMIT ?", (head, limit))
        return list(reversed(list(rows)))

    def actor(self, actor_id: str) -> Optional[dict]:
        row = self.db.execute("SELECT doc FROM actors WHERE id=?", (actor_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def put_actor(self, actor: dict) -> None:
        self.db.execute("INSERT INTO actors(id, doc) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET doc=excluded.doc",
                        (actor["id"], json.dumps(actor)))

    def actors(self, ids: Optional[Iterable[str]] = None) -> Dict[str, dict]:
        if ids is None:
            rows = self.db.execute("SELECT doc FROM actors ORDER BY id")
        else:
            wanted = list(ids)
            rows = self.db.execute(f"SELECT doc FROM actors WHERE id IN ({','.join('?' * len(wanted))}) ORDER BY id",
                                   wanted) if wanted else []
        return {doc["id"]: doc for doc in (json.loads(r[0]) for r in rows)}
