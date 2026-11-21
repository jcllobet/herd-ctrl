import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, Thread

import jwt

from .github import GitHubApp
from .store import Board, BoardError, positive_integer


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
TTL = 900


class RepositoryBoards:
    def __init__(self, database, origin, key, github, legacy_repo=None, bridges=None, slack=None):
        self.database = Path(database).resolve()
        self.directory = self.database.parent / (self.database.name + ".repos")
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.origin = origin.rstrip("/")
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", self.origin):
            raise ValueError("TASKBOARD_ORIGIN must be an HTTPS origin")
        if len(key.encode()) < 32:
            raise ValueError("TASKBOARD_JWT_SECRET needs at least 32 random bytes")
        self.key, self.github = key, github
        self.legacy_repo, self.bridges, self.slack = legacy_repo, bridges or {}, slack or {}
        with self.sessions() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions(
                hash TEXT PRIMARY KEY, uid INTEGER NOT NULL, repo TEXT NOT NULL, rid INTEGER NOT NULL,
                name TEXT NOT NULL, kind TEXT NOT NULL, github TEXT NOT NULL, refresh TEXT,
                expires INTEGER NOT NULL, until INTEGER NOT NULL)""")

    @classmethod
    def configured(cls, database):
        env = os.environ
        try:
            app = GitHubApp(env.get("TASKBOARD_APP_SLUG", "herd-ctrl"), env["TASKBOARD_CLIENT_ID"], env["TASKBOARD_CLIENT_SECRET"])
            return cls(database, env["TASKBOARD_ORIGIN"], env["TASKBOARD_JWT_SECRET"], app,
                       int(env.get("TASKBOARD_LEGACY_REPO_ID", 0)), json.loads(env.get("TASKBOARD_BRIDGES", "{}")),
                       json.loads(env.get("TASKBOARD_REPO_WEBHOOKS", "{}")))
        except (KeyError, ValueError) as exc:
            raise BoardError("invalid_input", "invalid hosted configuration; check the repository board settings") from exc

    @contextmanager
    def sessions(self):
        with closing(sqlite3.connect(self.directory / "sessions.db", timeout=60)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def board(self, rid, principal=None):
        positive_integer(rid, "repository ID")
        return Board(self.database if rid == self.legacy_repo else self.directory / f"{rid}.sqlite3", principal)

    def audience(self, rid):
        return f"{self.origin}/boards/{rid}"

    def issue(self, user, rid, name, kind):
        if kind == "bridge" and self.bridges.get(str(rid)) != user["id"]:
            raise BoardError("forbidden", "this account cannot run the Pastor bridge for this board")
        worker = f"{user['login']}/{name}" if name else None
        expires = int(time.time()) + TTL
        claims = dict(iss=self.origin, aud=self.audience(rid), sub=str(user["id"]), exp=expires,
                      uid=user["id"], login=user["login"], worker=worker, kind=kind, bridge=kind == "bridge")
        return {"access_token": jwt.encode(claims, self.key, algorithm="HS256"), "expires": expires,
                "url": self.audience(rid), "login": user["login"], "worker": worker}

    def login(self, repo, device_code, name="", kind="human"):
        if not isinstance(repo, str) or len(repo.split("/")) != 2 or not all(NAME.fullmatch(p) for p in repo.split("/")):
            raise BoardError("invalid_input", "expected OWNER/REPO")
        if kind not in ("human", "agent", "automation", "bridge") or not isinstance(name, str):
            raise BoardError("invalid_input", "invalid session identity")
        if (kind == "human" and name) or (kind != "human" and not NAME.fullmatch(name)):
            raise BoardError("invalid_input", "a worker session needs one short worker name")
        credentials = self.github.exchange(grant_type="urn:ietf:params:oauth:grant-type:device_code", device_code=device_code)
        user, rid = self.github.membership(credentials["access_token"], repo)
        result = self.issue(user, rid, name, kind)
        session = secrets.token_urlsafe(48)
        now = int(time.time())
        with self.sessions() as db:
            db.execute("DELETE FROM sessions WHERE until <= ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (self.digest(session), user["id"], repo, rid, name, kind, credentials["access_token"],
                        credentials.get("refresh_token"), now + credentials.get("expires_in", 2**31), now + 30*86400))
        return {**result, "session": session}

    @staticmethod
    def digest(session):
        return hashlib.sha256(session.encode()).hexdigest()

    def session_row(self, db, digest):
        row = db.execute("SELECT * FROM sessions WHERE hash=? AND until>?", (digest, time.time())).fetchone()
        if row is None:
            raise BoardError("unauthorized", "session expired or revoked; log in again")
        return row

    def refresh(self, session):
        """Recheck the original user and immutable repository ID before issuing another 15-minute token."""
        digest = self.digest(session)
        with self.sessions() as db:
            row = self.session_row(db, digest)
            if row["expires"] <= time.time() + 60:
                db.execute("BEGIN IMMEDIATE")
                row = self.session_row(db, digest)
                if row["expires"] <= time.time() + 60:
                    if not row["refresh"]:
                        raise BoardError("unauthorized", "GitHub login expired; log in again")
                    grant = self.github.exchange(grant_type="refresh_token", refresh_token=row["refresh"])
                    db.execute("UPDATE sessions SET github=?, refresh=?, expires=? WHERE hash=?",
                               (grant["access_token"], grant.get("refresh_token"), int(time.time()) + grant["expires_in"], digest))
                    row = self.session_row(db, digest)
                db.commit()
        user, rid = self.github.membership(row["github"], row["repo"])
        if (user["id"], rid) != (row["uid"], row["rid"]):
            raise BoardError("forbidden", "repository or account identity changed")
        with self.sessions() as db:
            self.session_row(db, digest)
            return self.issue(user, rid, row["name"], row["kind"])

    def authorize(self, rid, token):
        try:
            return jwt.decode(token, self.key, algorithms=["HS256"], issuer=self.origin, audience=self.audience(rid),
                              options={"require": ["exp", "sub", "uid", "login", "bridge", "kind"]})
        except jwt.InvalidTokenError:
            raise BoardError("unauthorized", "invalid, expired or wrong-board token") from None

    def auth(self, action, token, params):
        if action == "device":
            return self.github.device()
        if action == "login":
            return self.login(**params)
        if action == "refresh":
            return self.refresh(token)
        if action == "logout":
            with self.sessions() as db:
                db.execute("DELETE FROM sessions WHERE hash=?", (self.digest(token),))
            return {}
        raise BoardError("not_found", "unknown authentication operation")

    def operation(self, rid, principal, action, params):
        if not principal["bridge"]:
            worker = principal["worker"]
            if action == "claim" and (not worker or params.get("worker") != worker):
                raise BoardError("forbidden", "claim with the worker name from login")
            if action in ("next_wake", "ack_wake") and (not worker or params.get("destination") != worker):
                raise BoardError("forbidden", "this wake belongs to another worker")
            if action in ("note", "reopen", "answer") and not params.get("claim"):
                kind = principal["kind"]
                if params.get("actor_type") not in (None, kind):
                    raise BoardError("forbidden", "actor type differs from login")
                params.update(actor_type=kind, author=worker or principal["login"])
        return getattr(self.board(rid, principal), action)(**params)

    @contextmanager
    def maintenance(self):
        """Queue wakes on each repo disk, and deliver Slack questions only to its configured webhook."""
        from .notifications import post_question
        stop = Event()

        def run():
            while not stop.is_set():
                repos = {int(p.stem) for p in self.directory.glob("*.sqlite3") if p.stem.isdecimal()}
                if self.legacy_repo and self.database.exists():
                    repos.add(self.legacy_repo)
                for rid in repos:
                    board = self.board(rid)
                    try:
                        board.queue_wakes()
                        hook = self.slack.get(str(rid))
                        note = board.next_notification("slack") if hook else None
                        if note:
                            post_question(hook, note)
                            board.ack_notification(note["id"], "slack")
                    except (sqlite3.Error, OSError, BoardError) as exc:
                        print(f"Board {rid} maintenance failed: {type(exc).__name__}", flush=True)
                stop.wait(3)
        thread = Thread(target=run, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
