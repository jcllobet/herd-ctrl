from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .access import FULL, Access
from .board import Board, Caller
from .errors import BoardError, forbidden
from .log import Log
from .server import Api, Raw, issue_token, run_server

UI = Path(os.environ.get("TASKBOARD_UI_DIR") or Path(__file__).resolve().parents[2] / "board-ui")
PAGES = {"/app.js": ("app.js", "text/javascript"), "/board.js": ("board.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}

SESSION_COOKIE = "hb_session"
STATE_COOKIE = "hb_state"
COOKIE = "HttpOnly; Secure; SameSite=Lax"
SESSION_DAYS = 30
REFRESH_SECONDS = 6 * 3600
RECENT_DAYS = 90
SCHEMA = """
CREATE TABLE IF NOT EXISTS members (principal TEXT PRIMARY KEY, user_id INTEGER NOT NULL, login TEXT NOT NULL,
  avatar TEXT, repos TEXT NOT NULL, github TEXT, refresh TEXT, github_expires REAL, refreshed REAL NOT NULL);
CREATE TABLE IF NOT EXISTS web_sessions (hash TEXT PRIMARY KEY, principal TEXT NOT NULL, until REAL NOT NULL);
"""


def repo_channel(full_name: str) -> str:
    """`Acme/Pay.ments` as `repo/acme/pay-ments`: the channel a repository's threads and tasks live in, as Pastor names it."""
    segments = [re.sub(r"[^a-z0-9_-]+", "-", part.lower()).strip("-") or "x" for part in full_name.split("/")]
    return "repo/" + "/".join(s if s[0].isalnum() else "x" + s for s in segments)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def cookie(headers: dict, name: str) -> str:
    try:
        morsel = SimpleCookie(headers.get("cookie", "")).get(name)
    except CookieError:
        return ""
    return morsel.value if morsel else ""


class Members:
    """People signed in with GitHub: their login, and the repositories they may use through the App, as channels."""

    def __init__(self, board: Board, github, owners: List[str]):
        self.board = board
        self.github = github
        self.owners = {o.lower() for o in owners}
        board.log.db.executescript(SCHEMA)

    def principal(self, user: dict) -> str:
        return f"github:user:{user['id']}"

    def fetch_repos(self, token: str) -> Tuple[dict, List[dict]]:
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - RECENT_DAYS * 86400))
        user, repos = self.github.repositories(token, since)
        return user, [{"id": r["id"], "name": r["name"], "channel": repo_channel(r["name"])} for r in repos]

    def remember(self, credentials: dict) -> dict:
        """Store who signed in and what they may use, make their repositories' channels, and return the member."""
        token = credentials["access_token"]
        user, repos = self.fetch_repos(token)
        principal = self.principal(user)
        expires = time.time() + credentials.get("expires_in", 2 ** 31)
        with self.board.log.lock:
            self.board.log.db.execute(
                "INSERT INTO members VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(principal) DO UPDATE SET login=excluded.login, "
                "avatar=excluded.avatar, repos=excluded.repos, github=excluded.github, refresh=excluded.refresh, "
                "github_expires=excluded.github_expires, refreshed=excluded.refreshed",
                (principal, user["id"], user["login"], user.get("avatar_url"), json.dumps(repos), token,
                 credentials.get("refresh_token"), expires, time.time()))
        self.open_channels(principal, repos)
        self.board.write(lambda: self.board.seen(self.caller(principal)))
        return self.member(principal)

    def open_channels(self, principal: str, repos: List[dict]) -> None:
        caller = self.caller(principal)
        for repo in repos:
            if not self.board.log.db.execute("SELECT 1 FROM channels WHERE path=?", (repo["channel"],)).fetchone():
                self.board.create_channel(caller, {"path": repo["channel"]})

    def member(self, principal: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT * FROM members WHERE principal=?", (principal,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["repos"] = json.loads(out["repos"])
        return out

    def refresh_if_stale(self, member: dict) -> dict:
        """Read the member's repositories from GitHub again when the list is more than a few hours old."""
        if time.time() - member["refreshed"] < REFRESH_SECONDS or not member["github"]:
            return member
        try:
            token = member["github"]
            if member["github_expires"] and member["github_expires"] <= time.time() + 60 and member["refresh"]:
                grant = self.github.exchange(grant_type="refresh_token", refresh_token=member["refresh"])
                return self.remember(grant)
            return self.remember({"access_token": token, "refresh_token": member["refresh"],
                                  "expires_in": max(60, int((member["github_expires"] or time.time() + 3600) - time.time()))})
        except Exception as error:
            print(f"refreshing {member['login']}'s repositories failed: {type(error).__name__}", flush=True)
            return member

    def caller(self, principal: str) -> Caller:
        member = self.member(principal)
        if member is None:
            raise BoardError(401, "unauthorized", "this account hasn't signed in here", "sign in with GitHub again")
        owner = member["login"].lower() in self.owners
        access = FULL if owner else Access.of({f"{r['channel']}/": "all" for r in member["repos"]} or {"*": []})
        caller = Caller(principal, "person", member["login"], member["login"], access, member["avatar"])
        caller.extra["member"] = member
        if owner:
            caller.extra["owner"] = True
        return caller

    def start_session(self, principal: str) -> str:
        session = secrets.token_urlsafe(32)
        with self.board.log.lock:
            self.board.log.db.execute("DELETE FROM web_sessions WHERE until<=?", (time.time(),))
            self.board.log.db.execute("INSERT INTO web_sessions VALUES (?,?,?)",
                                      (digest(session), principal, time.time() + SESSION_DAYS * 86400))
        return session

    def session_principal(self, session: str) -> Optional[str]:
        row = self.board.log.db.execute("SELECT principal FROM web_sessions WHERE hash=? AND until>?",
                                        (digest(session), time.time())).fetchone()
        return row[0] if row else None

    def end_session(self, session: str) -> None:
        with self.board.log.lock:
            self.board.log.db.execute("DELETE FROM web_sessions WHERE hash=?", (digest(session),))


class HostedApi(Api):
    """The Board protocol for herdctrl: people sign in with GitHub, and each repository they may use is a channel."""

    def __init__(self, board: Board, members: Members, origin: str, mount: str = "/api/board"):
        super().__init__(board, mount, starting_grants=[])
        self.members = members
        self.origin = origin.rstrip("/")
        self.authenticators = [self.web_session, self.bearer]

    def web_session(self, headers: dict) -> Optional[Caller]:
        session = cookie(headers, SESSION_COOKIE)
        if not session:
            return None
        principal = self.members.session_principal(session)
        if principal is None:
            raise BoardError(401, "unauthorized", "your session ended", "sign in again")
        if headers.get(":method") == "POST":
            origin = headers.get("origin") or ""
            if urlsplit(origin).netloc != urlsplit(self.origin).netloc:
                raise forbidden("a write with a session cookie comes from this site's own pages")
        return self.member_caller(principal)

    def member_caller(self, principal: str) -> Caller:
        member = self.members.member(principal)
        if member is not None:
            self.members.refresh_if_stale(member)
        return self.members.caller(principal)

    def admit(self, caller: Caller) -> Caller:
        if caller.principal.startswith("github:user:"):
            member_caller = self.member_caller(caller.principal)
            member_caller.access = member_caller.access.narrow(caller.access)
            granted = self.grants.access_for({"kind": "user", "userId": caller.principal.split(":", 2)[-1], "member": True})
            if granted is not None and not member_caller.extra.get("owner"):
                member_caller.access = member_caller.access.union(granted.narrow(caller.access))
            member_caller.extra["who"] = {"kind": "user", "userId": caller.principal.split(":", 2)[-1], "member": True}
            member_caller.expires = caller.expires
            return member_caller
        return super().admit(caller)

    def device_start(self) -> dict:
        device = upstream(self.members.github.device)
        return {key: device[key] for key in ("device_code", "user_code", "verification_uri", "expires_in", "interval")
                if key in device}

    def device_login(self, body: dict) -> dict:
        """Finish a CLI's GitHub device login: a bearer token for the person, for `vb` or an agent."""
        device_code = (body or {}).get("device_code")
        if not isinstance(device_code, str) or not device_code:
            raise BoardError(400, "invalid_request", "device_code is required")
        credentials = upstream(lambda: self.members.github.exchange(
            grant_type="urn:ietf:params:oauth:grant-type:device_code", device_code=device_code))
        member = upstream(lambda: self.members.remember(credentials))
        token = issue_token(self.board.log, member["principal"], "person", member["login"], member["login"],
                            avatar=member["avatar"])
        return {"url": self.origin + self.mount, "token": token, "login": member["login"],
                "principal": member["principal"], "channels": [r["channel"] for r in member["repos"]]}

    def page(self, method: str, path: str, query: Dict[str, List[str]], headers: dict,
             read_body: Callable[[], bytes]) -> Optional[Tuple[int, object]]:
        """The site around the board: the landing page, the dashboard, and GitHub sign-in; None for the board's API."""
        if path.startswith(self.mount + "/") or path == self.mount:
            return None
        if method == "GET" and path == "/":
            return 200, self.file("home.html", "text/html")
        if method == "GET" and path in PAGES:
            return 200, self.file(*PAGES[path])
        if method == "GET" and (path == "/dashboard" or path.startswith("/dashboard/")):
            session = cookie(headers, SESSION_COOKIE)
            if session and self.members.session_principal(session):
                return 200, self.file("index.html", "text/html")
            return self.sign_in()
        if method == "GET" and path == "/auth/callback":
            return self.callback(query, headers)
        if method == "GET" and path == "/auth/signout":
            session = cookie(headers, SESSION_COOKIE)
            if session:
                self.members.end_session(session)
            return 302, Raw([("Location", "/"), ("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; Max-Age=0; {COOKIE}")], b"")
        if method == "POST" and path == "/auth/device":
            return 200, self.device_start()
        if method == "POST" and path == "/auth/login":
            raw = read_body()
            return 200, self.device_login(json.loads(raw) if raw else {})
        raise BoardError(404, "not_found", f"no page {path}")

    @staticmethod
    def file(name: str, kind: str) -> Raw:
        return Raw([("Content-Type", f"{kind}; charset=utf-8"), ("Cache-Control", "no-store")], (UI / name).read_bytes())

    def sign_in(self) -> Tuple[int, Raw]:
        state = secrets.token_urlsafe(24)
        location = self.members.github.authorize_url(self.origin + "/auth/callback", state)
        return 302, Raw([("Location", location), ("Cache-Control", "no-store"),
                         ("Set-Cookie", f"{STATE_COOKIE}={state}; Path=/auth/callback; Max-Age=600; {COOKIE}")], b"")

    def callback(self, query: Dict[str, List[str]], headers: dict) -> Tuple[int, Raw]:
        state, code = query.get("state", [""])[0], query.get("code", [""])[0]
        expected = cookie(headers, STATE_COOKIE)
        if not (state and code and expected and secrets.compare_digest(state, expected)):
            raise BoardError(401, "unauthorized", "sign-in expired or came from another browser", "open the dashboard again")
        credentials = upstream(lambda: self.members.github.exchange(code=code, redirect_uri=self.origin + "/auth/callback"))
        member = upstream(lambda: self.members.remember(credentials))
        session = self.members.start_session(member["principal"])
        return 302, Raw([("Location", "/dashboard"), ("Cache-Control", "no-store"),
                         ("Set-Cookie", f"{STATE_COOKIE}=; Path=/auth/callback; Max-Age=0; {COOKIE}"),
                         ("Set-Cookie", f"{SESSION_COOKIE}={session}; Path=/; Max-Age={SESSION_DAYS * 86400}; {COOKIE}")],
                        b"")


def upstream(call: Callable):
    """Run a GitHub call, turning the old taskboard's errors into the Board protocol's."""
    try:
        return call()
    except BoardError:
        raise
    except Exception as error:
        code = getattr(error, "code", None)
        if code in ("authorization_pending", "slow_down"):
            raise BoardError(428, code, "waiting for GitHub device authorization") from None
        if code in ("unauthorized", "forbidden"):
            raise BoardError(401 if code == "unauthorized" else 403, code, str(error)) from None
        if code is not None:
            raise BoardError(502, "upstream_error", f"GitHub: {error}") from None
        raise


def serve_hosted(directory: Path, host: str, port: int, origin: str, github, owners: List[str],
                 slack: Optional[dict] = None, github_sync: Optional[dict] = None,
                 linear_sync: Optional[dict] = None) -> None:
    """Serve herdctrl: the board at /api/board, its pages, GitHub sign-in, and configured Slack/GitHub/Linear syncs."""
    log = Log(directory / "board.sqlite3")
    board = Board(log, origin + "/api/board")
    api = HostedApi(board, Members(board, github, owners), origin)
    if slack:
        from .slack import SlackApi, SlackSync
        mirror = SlackSync(board, api.sync, api.files,
                           SlackApi(slack["token"], slack.get("base", "https://slack.com/api/")),
                           slack["secret"], slack["mirrors"], allow_join=slack.get("join", True))
        mirror.start()
        api.webhooks["slack"] = mirror.webhook
    if github_sync:
        from .github_sync import GitHubApi, GitHubSync
        gh_api = GitHubApi(token=github_sync.get("token"), app_id=github_sync.get("app_id"),
                           private_key=github_sync.get("private_key"), installation_id=github_sync.get("installation_id"),
                           base=github_sync.get("base", "https://api.github.com"))
        gh_mirror = GitHubSync(board, api.sync, gh_api, github_sync["secret"], github_sync["repos"],
                               bot_user_id=github_sync.get("bot_user_id"))
        gh_mirror.start()
        api.webhooks["github"] = gh_mirror.webhook
    if linear_sync:
        from .linear_sync import LinearApi, LinearSync
        lin_api = LinearApi(token=linear_sync.get("token"), client_id=linear_sync.get("client_id"),
                            client_secret=linear_sync.get("client_secret"),
                            endpoint=linear_sync.get("endpoint", "https://api.linear.app/graphql"))
        lin_mirror = LinearSync(board, api.sync, lin_api, linear_sync["secret"], linear_sync["teams"])
        lin_mirror.start()
        api.webhooks["linear"] = lin_mirror.webhook
    run_server(api, host, port, origin, api.page)
