from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Dict, List

from .access import FULL
from .board import Board, Caller
from .tasks import Tasks

PROFILE_CHARS = re.compile(r"[^a-z0-9-]+")
WORKFLOW_NOTE = re.compile(r"^(Claimed task\.|Done: |Failed: |Released task\.|Reopened task\.)")


def profile_name(author: str) -> str:
    """An old note author as a profile name: lowercase letters, digits, and dashes, starting with a letter."""
    name = PROFILE_CHARS.sub("-", author.lower()).strip("-")[:32] or "worker"
    return name if name[0].isalpha() else f"w-{name}"[:32]


def import_taskboard(old: Path, tasks: Tasks, channel: str, owner: Caller) -> Dict[int, int]:
    """Copy an old taskboard SQLite queue into `channel`: each task as a thread that is a task.

    Each old task becomes a root posted by `owner`, with its dependencies, its assignee as one of the
    owner's profiles, its notes as replies by profiles named after their authors, and its outcome:
    done and failed tasks are claimed and settled, a pending human question holds the task, and a
    running claim is not carried over, so that task is ready again. The old file is only read.
    Returns each old task ID with its new root's ID.
    """
    board = tasks.board
    source = sqlite3.connect(f"file:{old}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    rows = source.execute("SELECT * FROM tasks ORDER BY id").fetchall()
    needs: Dict[int, List[int]] = {}
    for row in source.execute("SELECT task_id, prerequisite_id FROM needs ORDER BY task_id, prerequisite_id"):
        needs.setdefault(row[0], []).append(row[1])
    notes: Dict[int, list] = {}
    for row in source.execute("SELECT * FROM notes ORDER BY id"):
        notes.setdefault(row["task_id"], []).append(row)
    pending = {row[0] for row in source.execute(
        "SELECT note_id FROM human_requests WHERE answer_note_id IS NULL")} if has_table(source, "human_requests") else set()
    columns = {row[1] for row in source.execute("PRAGMA table_info(tasks)")}
    source.close()

    def as_profile(author: str) -> Caller:
        return Caller(owner.principal, owner.kind, owner.handle, owner.name, FULL, owner.avatar, profile_name(author))

    def run() -> Dict[int, int]:
        mapped: Dict[int, int] = {}
        board.seen(owner)
        for row in rows:
            root = board.new_root(owner, channel, row["instruction"], {"imported": "taskboard"}, True, str(uuid.uuid4()))
            mapped[row["id"]] = root["id"]
            about = {"id": root["id"], "thread": root["thread"]}
            target = row["target"] if "target" in columns else None
            assigned = f"{owner.principal}+{profile_name(target)}" if target else None
            waits_for = [mapped[n] for n in needs.get(row["id"], [])]
            tasks.event("task.created", dict(about, needs=waits_for, **{"for": assigned}, by=owner.author()), root)
            if waits_for and all(board.log.message(n)["task"]["state"] == "completed" for n in waits_for):
                tasks.event("task.ready", about, root)
            question = None
            for note in notes.get(row["id"], []):
                if WORKFLOW_NOTE.match(note["text"]):
                    continue
                author = as_profile(note["author"])
                board.seen(author)
                board.new_message(author, channel, note["text"], {}, True, root["thread"], root["id"])
                if note["id"] in pending:
                    question = note["text"]
            worker = as_profile(last_worker(notes.get(row["id"], [])) or "worker")
            if row["state"] in ("done", "failed"):
                board.seen(worker)
                tasks.claim_events(root, worker, None, uuid.uuid4().hex)
                epoch = root["task"]["epoch"]
                if row["state"] == "done":
                    tasks.event("task.completed", dict(about, epoch=epoch, result=(row["result"] or None), by=worker.author()), root)
                    tasks.readied(root["id"])
                else:
                    reason = row["result"] or "failed before the move to the new board"
                    tasks.event("task.failed", dict(about, epoch=epoch, reason=reason[:1000], by=worker.author()), root)
            elif question is not None:
                tasks.event("task.blocked", dict(about, kind="needs_input", reason=question[:1000], by=worker.author()), root)
        return mapped

    return board.write(run)


def import_hosted(old_database: Path, legacy_repo: int, tasks: Tasks, channel_of) -> Dict[str, int]:
    """Copy every repository queue of the old hosted taskboard into its repository's channel, once.

    The old layout is `board.sqlite3` for the legacy repository, and `board.sqlite3.repos/<id>.sqlite3` for each
    other one, with `sessions.db` beside them naming the repositories people signed in to. A queue already
    imported is skipped, so a restart imports nothing twice. Returns each channel with how many tasks it got.
    """
    board = tasks.board
    board.log.db.execute("CREATE TABLE IF NOT EXISTS imported (source TEXT PRIMARY KEY, channel TEXT NOT NULL, tasks INTEGER NOT NULL)")
    repos_dir = old_database.parent / (old_database.name + ".repos")
    names: Dict[int, str] = {}
    sessions = repos_dir / "sessions.db"
    if sessions.is_file():
        db = sqlite3.connect(f"file:{sessions}?mode=ro", uri=True)
        try:
            for repo, rid in db.execute("SELECT repo, rid FROM sessions"):
                names[rid] = repo
            for (repos,) in db.execute("SELECT repos FROM viewers"):
                names.update({r["id"]: r["name"] for r in json.loads(repos)})
        except sqlite3.Error:
            pass
        db.close()
    sources = {}
    if old_database.is_file() and legacy_repo:
        sources[legacy_repo] = old_database
    for path in sorted(repos_dir.glob("*.sqlite3")) if repos_dir.is_dir() else []:
        if path.stem.isdecimal():
            sources[int(path.stem)] = path
    owner = Caller("herdctrl:import", "person", "herdctrl", "herdctrl", FULL)
    done: Dict[str, int] = {}
    for rid, path in sources.items():
        if board.log.db.execute("SELECT 1 FROM imported WHERE source=?", (str(path),)).fetchone():
            continue
        if not has_table(sqlite3.connect(f"file:{path}?mode=ro", uri=True), "tasks"):
            continue
        channel = channel_of(names[rid]) if rid in names else f"repo/id-{rid}"
        mapped = import_taskboard(path, tasks, channel, owner)
        with board.log.lock:
            board.log.db.execute("INSERT INTO imported VALUES (?,?,?)", (str(path), channel, len(mapped)))
        done[channel] = len(mapped)
    return done


def last_worker(notes: list) -> str:
    for note in reversed(notes):
        if note["actor_type"] == "agent":
            return note["author"]
    return ""


def has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
