import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from functools import partial

import jwt

from .github import GitHubApp
from .remote import ACTIONS
from .store import Board, BoardError, positive_integer
from .web import FILES, UI, failure, redirect, reply, static, viewer_api


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
BOARD_PAGE = re.compile(r"/boards/([1-9][0-9]{0,18})(/.*)?")
COOKIE = "HttpOnly; Secure; SameSite=Lax"
HOME = UI / "home.html"
DEFAULT_JWT_MINUTES = 12 * 60
RECENT_DAYS = 15


class RepositoryBoards:
    def __init__(self, database, origin, key, github, legacy_repo=None, bridges=None, slack=None,
                 jwt_minutes=DEFAULT_JWT_MINUTES):
        self.database = Path(database).resolve()
        self.directory = self.database.parent / (self.database.name + ".repos")
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.origin = origin.rstrip("/")
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", self.origin):
            raise ValueError("TASKBOARD_ORIGIN must be an HTTPS origin")
        if len(key.encode()) < 32:
            raise ValueError("TASKBOARD_JWT_SECRET needs at least 32 random bytes")
        self.jwt_seconds = 60 * positive_integer(jwt_minutes, "TASKBOARD_JWT_TTL_MINUTES")
        self.key, self.github = key, github
        self.legacy_repo, self.bridges, self.slack = legacy_repo, bridges or {}, slack or {}
        with self.sessions() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions(
                hash TEXT PRIMARY KEY, uid INTEGER NOT NULL, repo TEXT NOT NULL, rid INTEGER NOT NULL,
                name TEXT NOT NULL, kind TEXT NOT NULL, github TEXT NOT NULL, refresh TEXT,
                expires INTEGER NOT NULL, until INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS viewers(
                hash TEXT PRIMARY KEY, uid INTEGER NOT NULL, login TEXT NOT NULL,
                repos TEXT NOT NULL, until INTEGER NOT NULL)""")

    @classmethod
    def configured(cls, database):
        env = os.environ
        try:
            app = GitHubApp(env.get("TASKBOARD_APP_SLUG", "herd-ctrl"), env["TASKBOARD_CLIENT_ID"], env["TASKBOARD_CLIENT_SECRET"])
            return cls(database, env["TASKBOARD_ORIGIN"], env["TASKBOARD_JWT_SECRET"], app,
                       int(env.get("TASKBOARD_LEGACY_REPO_ID", 0)), json.loads(env.get("TASKBOARD_BRIDGES", "{}")),
                       json.loads(env.get("TASKBOARD_REPO_WEBHOOKS", "{}")),
                       jwt_minutes=int(env.get("TASKBOARD_JWT_TTL_MINUTES", DEFAULT_JWT_MINUTES)))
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
        expires = int(time.time()) + self.jwt_seconds
        claims = dict(iss=self.origin, aud=self.audience(rid), sub=str(user["id"]), exp=expires,
                      login=user["login"], worker=worker, kind=kind)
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
        """Recheck the original user and immutable repository ID before issuing a fresh token."""
        digest = self.digest(session)
        with self.sessions() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.session_row(db, digest)
            token = row["github"]
            if row["expires"] <= time.time() + 60:
                if not row["refresh"]:
                    raise BoardError("unauthorized", "GitHub login expired; log in again")
                grant = self.github.exchange(grant_type="refresh_token", refresh_token=row["refresh"])
                token = grant["access_token"]
                db.execute("UPDATE sessions SET github=?, refresh=?, expires=? WHERE hash=?",
                           (token, grant.get("refresh_token"), int(time.time()) + grant["expires_in"], digest))
        user, rid = self.github.membership(token, row["repo"])
        if (user["id"], rid) != (row["uid"], row["rid"]):
            raise BoardError("forbidden", "repository or account identity changed")
        with self.sessions() as db:
            self.session_row(db, digest)
            return self.issue(user, rid, row["name"], row["kind"])

    def authorize(self, rid, token):
        try:
            return jwt.decode(token, self.key, algorithms=["HS256"], issuer=self.origin, audience=self.audience(rid),
                              options={"require": ["exp", "sub", "login", "kind"]})
        except jwt.InvalidTokenError:
            raise BoardError("unauthorized", "invalid, expired or wrong-board token") from None

    def logout(self, session):
        with self.sessions() as db:
            db.execute("DELETE FROM sessions WHERE hash=?", (self.digest(session),))
        return {}

    def resolve(self, path, authorization):
        """Return the operation for this request after verifying its repository audience."""
        token = authorization[7:] if authorization.startswith("Bearer ") else ""
        auth_routes = {"/auth/device": self.github.device, "/auth/login": self.login,
                       "/auth/refresh": partial(self.refresh, token), "/auth/logout": partial(self.logout, token)}
        if path in auth_routes:
            return auth_routes[path]
        match = re.fullmatch(r"/boards/([1-9][0-9]{0,18})/v1/([a-z_]+)", path)
        if not match or match[2] not in ACTIONS:
            raise BoardError("not_found", "unknown repository board operation")
        rid = int(match[1])
        return partial(self.operation, rid, self.authorize(rid, token), match[2])

    def web(self, method, path, query, headers, read_body):
        """Serve the browser viewer and its GitHub sign-in, or return None for CLI and worker API paths.

        A person signs in through the GitHub App's web flow. The server keeps their login and the
        repositories they may use through the App for the JWT lifetime, and the browser holds only
        a random HttpOnly session cookie. The viewer is read-only and never creates a board.
        """
        if method == "GET" and path.lstrip("/") in FILES and path != "/":
            return static(path.lstrip("/"))
        if method == "GET" and path == "/auth/callback":
            return self.web_callback(query, headers)
        if method == "GET" and path == "/auth/signout":
            return self.web_signout(headers)
        if method == "GET" and path == "/":
            return 200, [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store")], HOME.read_bytes()
        match = BOARD_PAGE.fullmatch(path)
        if method == "GET" and (path == "/dashboard/" or match and not (match[2] or "").startswith("/v1/")):
            return redirect("/dashboard")
        if path != "/dashboard" and not path.startswith("/api/"):
            return None
        viewer = self.viewer(headers)
        if path == "/dashboard":
            if method != "GET":
                return None
            return static("") if viewer else self.web_login()
        if viewer is None:
            return reply(401, {"error": "unauthorized", "message": "sign in again", "signin": "/dashboard"})
        repos = {repo["id"]: repo["name"] for repo in viewer["repos"]}
        listed = [{"id": rid, "name": name, "board": self.has_board(rid)} for rid, name in repos.items()]
        me = {"login": viewer["login"], "at": self.origin.removeprefix("https://"), "readonly": True, "repos": listed}

        def open_board(rid):
            if rid not in repos:
                raise BoardError("not_found", f"repository {rid} is not available to {viewer['login']}")
            if not self.has_board(rid):
                return (lambda name, **params: []), False
            board = self.board(rid)
            return (lambda name, **params: getattr(board, name)(**params)), False

        return viewer_api(path[1:], method, headers, read_body, me, open_board)

    def has_board(self, rid):
        return rid == self.legacy_repo or (self.directory / f"{rid}.sqlite3").is_file()

    @staticmethod
    def cookie(headers, name):
        try:
            morsel = SimpleCookie(headers.get("Cookie", "")).get(name)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def viewer(self, headers):
        """Return the signed-in viewer's login and repositories, or None."""
        token = self.cookie(headers, "tb_viewer")
        if not token:
            return None
        with self.sessions() as db:
            row = db.execute("SELECT login, repos FROM viewers WHERE hash=? AND until>?",
                             (self.digest(token), time.time())).fetchone()
        return {"login": row["login"], "repos": json.loads(row["repos"])} if row else None

    def web_login(self):
        nonce = secrets.token_urlsafe(24)
        location = self.github.authorize_url(self.origin + "/auth/callback", nonce)
        return redirect(location, [("Set-Cookie", f"tb_state={nonce}; Path=/auth/callback; Max-Age=600; {COOKIE}")])

    def web_callback(self, query, headers):
        """Finish the GitHub web flow: check the state nonce, read the viewer's repositories, start a session."""
        state, code = query.get("state", [""])[0], query.get("code", [""])[0]
        expected = self.cookie(headers, "tb_state")
        clear = ("Set-Cookie", f"tb_state=; Path=/auth/callback; Max-Age=0; {COOKIE}")
        try:
            if not (state and code and expected and secrets.compare_digest(state, expected)):
                raise BoardError("unauthorized", "sign-in expired or came from another browser; open the board again")
            token = self.github.exchange(code=code, redirect_uri=self.origin + "/auth/callback")["access_token"]
            user, repos = self.github.repositories(token)
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - RECENT_DAYS * 86400))
            repos = [{"id": r["id"], "name": r["name"]} for r in repos if (r["pushed"] or "") >= since]
        except BoardError as exc:
            status, extra, body = failure(exc)
            return status, [*extra, clear], body
        session = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.sessions() as db:
            db.execute("DELETE FROM viewers WHERE until <= ?", (now,))
            db.execute("INSERT INTO viewers VALUES (?,?,?,?,?)",
                       (self.digest(session), user["id"], user["login"], json.dumps(repos), now + self.jwt_seconds))
        cookie = ("Set-Cookie", f"tb_viewer={session}; Path=/; Max-Age={self.jwt_seconds}; {COOKIE}")
        return redirect("/dashboard", [clear, cookie])

    def web_signout(self, headers):
        token = self.cookie(headers, "tb_viewer")
        if token:
            with self.sessions() as db:
                db.execute("DELETE FROM viewers WHERE hash=?", (self.digest(token),))
        body = b'<!doctype html><meta charset="utf-8"><title>taskboard</title><p>Signed out. <a href="/dashboard">Sign in again</a></p>'
        return 200, [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store"),
                     ("Set-Cookie", f"tb_viewer=; Path=/; Max-Age=0; {COOKIE}")], body

    def operation(self, rid, principal, action, /, **params):
        if principal["kind"] != "bridge":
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

    def maintain(self):
        """Queue wakes and deliver pending Slack questions to each repository's own webhook."""
        from .notifications import post_question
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
