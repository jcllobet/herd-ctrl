from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .access import PERMISSIONS, Access
from .board import Caller
from .errors import BoardError, forbidden, invalid
from .log import now_iso

ROLES = ("owner", "member", "viewer")
ROLE_CAPS = {"owner": None, "member": None, "viewer": ("read", "react")}
SCOPE_PERMS = {
    "read:board": ("read",),
    "write:board": ("read", "post", "react", "label"),
    "sync:board": ("read", "sync"),
    "admin:board": PERMISSIONS,
}
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
APP_TOKEN_HOURS = 12

SCHEMA = """
CREATE TABLE IF NOT EXISTS boards (
  id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  is_default INTEGER NOT NULL DEFAULT 0, created_by TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS roles (
  login TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('owner','member','viewer')), updated_by TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS apps (
  client_id TEXT PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  secret_hash TEXT NOT NULL, scopes TEXT NOT NULL, created_by TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_tokens (
  hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, expires REAL NOT NULL
);
"""


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def slugify(name: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower()).strip("-_")
    return clean[:64]


def app_cap(scopes: List[str]) -> Tuple[str, ...]:
    perms = set()
    for scope in scopes:
        if scope not in SCOPE_PERMS:
            raise invalid(f"unknown scope {scope!r}: use {', '.join(SCOPE_PERMS)}")
        perms.update(SCOPE_PERMS[scope])
    return tuple(p for p in PERMISSIONS if p in perms)


class Workspace:
    """Shared team metadata across boards: team roles, installed apps, and the named boards registry."""

    def __init__(self, directory: Path, origin: str, initial_owners: List[str]):
        self.directory = directory
        self.origin = origin.rstrip("/")
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "workspace.sqlite3"
        self.local = threading.local()
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        with self.lock:
            if self.db.execute("SELECT COUNT(*) FROM boards").fetchone()[0] == 0:
                self.db.execute("INSERT INTO boards VALUES (?,?,?,?,?,?)",
                                ("brd_general", "general", "General", 1, "system", now_iso()))
            for login in initial_owners:
                clean = login.strip().lower()
                if clean:
                    self.db.execute("INSERT OR IGNORE INTO roles VALUES (?,?,?,?)",
                                    (clean, "owner", "system", now_iso()))

    @property
    def db(self) -> sqlite3.Connection:
        conn = getattr(self.local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA synchronous=NORMAL")
            self.local.conn = conn
        return conn

    # ---- team roles -------------------------------------------------------------------------

    def role_of(self, login: str) -> str:
        row = self.db.execute("SELECT role FROM roles WHERE login=?", (login.lower(),)).fetchone()
        return row["role"] if row else "member"

    def list_roles(self) -> List[dict]:
        rows = self.db.execute("SELECT login, role, updated_by, updated_at FROM roles ORDER BY login").fetchall()
        return [dict(r) for r in rows]

    def set_role(self, actor_login: str, target_login: str, role: str) -> dict:
        if role not in ROLES:
            raise invalid(f"role must be one of {', '.join(ROLES)}")
        clean = target_login.strip().lower()
        if not clean or len(clean) > 100:
            raise invalid("login is required")
        with self.lock:
            self.db.execute(
                "INSERT INTO roles VALUES (?,?,?,?) ON CONFLICT(login) DO UPDATE SET role=excluded.role, "
                "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                (clean, role, actor_login, now_iso()))
        return {"login": clean, "role": role}

    # ---- installed apps ---------------------------------------------------------------------

    def list_apps(self) -> List[dict]:
        rows = self.db.execute("SELECT client_id, slug, name, scopes, created_by, created_at FROM apps ORDER BY slug").fetchall()
        return [{"clientId": r["client_id"], "slug": r["slug"], "name": r["name"],
                 "scopes": json.loads(r["scopes"]), "createdBy": r["created_by"], "createdAt": r["created_at"]} for r in rows]

    def get_app(self, client_id_or_slug: str) -> Optional[dict]:
        row = self.db.execute("SELECT * FROM apps WHERE client_id=? OR slug=?",
                              (client_id_or_slug, client_id_or_slug.lower())).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["scopes"] = json.loads(out["scopes"])
        return out

    def create_app(self, actor: str, body: dict) -> dict:
        if not isinstance(body, dict):
            raise invalid("body is a JSON object")
        name = (body.get("name") or "").strip()
        if not name or len(name) > 80:
            raise invalid("name is 1 to 80 characters")
        slug = (body.get("slug") or slugify(name)).strip().lower()
        if not SLUG.match(slug):
            raise invalid("slug is lowercase letters, numbers, - and _")
        scopes = body.get("scopes") or ["read:board", "write:board"]
        if not isinstance(scopes, list) or not scopes:
            raise invalid("scopes is a non-empty list")
        app_cap(scopes)
        client_id = "app_" + secrets.token_hex(8)
        client_secret = "hcs_" + secrets.token_urlsafe(32)
        created_at = now_iso()
        with self.lock:
            if self.db.execute("SELECT 1 FROM apps WHERE slug=?", (slug,)).fetchone():
                raise BoardError(409, "app_exists", f"an app with slug {slug} already exists")
            self.db.execute("INSERT INTO apps VALUES (?,?,?,?,?,?,?)",
                            (client_id, slug, name, digest(client_secret), json.dumps(scopes), actor, created_at))
        return {"app": {"clientId": client_id, "slug": slug, "name": name, "scopes": scopes,
                        "createdBy": actor, "createdAt": created_at}, "client_secret": client_secret}

    def revoke_app(self, client_id: str) -> dict:
        with self.lock:
            cur = self.db.execute("DELETE FROM apps WHERE client_id=? OR slug=?", (client_id, client_id.lower()))
            self.db.execute("DELETE FROM app_tokens WHERE client_id=?", (client_id,))
        return {"revoked": cur.rowcount > 0}

    def issue_app_token(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise invalid("body is a JSON object")
        cid, secret = body.get("client_id") or body.get("clientId"), body.get("client_secret") or body.get("clientSecret")
        if not isinstance(cid, str) or not isinstance(secret, str):
            raise invalid("client_id and client_secret are required")
        app = self.get_app(cid)
        if app is None or not hmac.compare_digest(digest(secret), app["secret_hash"]):
            raise BoardError(401, "unauthorized", "invalid app credentials")
        token = "tba_" + secrets.token_urlsafe(32)
        expires = time.time() + APP_TOKEN_HOURS * 3600
        with self.lock:
            self.db.execute("DELETE FROM app_tokens WHERE expires<=?", (time.time(),))
            self.db.execute("INSERT INTO app_tokens VALUES (?,?,?)", (digest(token), app["client_id"], expires))
        exp_iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(expires))
        return {"access_token": token, "token_type": "Bearer", "expires_at": exp_iso,
                "app": {"clientId": app["client_id"], "slug": app["slug"], "name": app["name"], "scopes": app["scopes"]}}

    def authenticate_app(self, headers: dict) -> Optional[Caller]:
        auth = headers.get("authorization", "")
        if not auth.startswith("Bearer tba_"):
            return None
        row = self.db.execute("SELECT client_id, expires FROM app_tokens WHERE hash=?", (digest(auth[7:]),)).fetchone()
        if row is None or row["expires"] <= time.time():
            raise BoardError(401, "unauthorized", "invalid or expired app token")
        app = self.get_app(row["client_id"])
        if app is None:
            raise BoardError(401, "unauthorized", "app was revoked")
        cap = app_cap(app["scopes"])
        exp_iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(row["expires"]))
        caller = Caller(f"herdctrl:app:{app['client_id']}", "deployment", app["slug"], app["name"],
                        Access.of({"*": list(cap)}), expires=exp_iso)
        caller.extra["who"] = {"kind": "app", "clientId": app["client_id"], "teamApp": True}
        caller.extra["cap_name"] = "app"
        caller.extra["cap_perms"] = cap
        return caller

    # ---- named boards -----------------------------------------------------------------------

    def board_view(self, row) -> dict:
        url = f"{self.origin}/api/board" if row["is_default"] else f"{self.origin}/api/boards/{row['slug']}"
        return {"id": row["id"], "slug": row["slug"], "name": row["name"], "default": bool(row["is_default"]), "url": url}

    def list_boards(self) -> dict:
        rows = self.db.execute("SELECT * FROM boards ORDER BY is_default DESC, slug").fetchall()
        boards = [self.board_view(r) for r in rows]
        default_id = next((b["id"] for b in boards if b["default"]), None)
        return {"boards": boards, "defaultBoardId": default_id}

    def get_board(self, slug: str) -> Optional[dict]:
        row = self.db.execute("SELECT * FROM boards WHERE slug=?", (slug.lower(),)).fetchone()
        return self.board_view(row) if row else None

    def create_board(self, actor: str, body: dict) -> dict:
        if not isinstance(body, dict):
            raise invalid("body is a JSON object")
        name = (body.get("name") or "").strip()
        if not name or len(name) > 80:
            raise invalid("name is 1 to 80 characters")
        slug = (body.get("slug") or slugify(name)).strip().lower()
        if not SLUG.match(slug):
            raise invalid("slug is lowercase letters, numbers, - and _")
        bid = "brd_" + secrets.token_hex(6)
        with self.lock:
            if self.db.execute("SELECT 1 FROM boards WHERE slug=?", (slug,)).fetchone():
                raise BoardError(409, "board_exists", f"a board named {slug} already exists")
            self.db.execute("INSERT INTO boards VALUES (?,?,?,?,?,?)", (bid, slug, name, 0, actor, now_iso()))
            row = self.db.execute("SELECT * FROM boards WHERE id=?", (bid,)).fetchone()
        return {"board": self.board_view(row)}

    def board_dir(self, slug: str) -> Path:
        if slug == "general":
            return self.directory
        return self.directory / "boards" / slug
