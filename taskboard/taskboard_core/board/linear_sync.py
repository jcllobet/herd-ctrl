from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .access import FULL
from .board import Board, Caller
from .errors import BoardError
from .github_sync import slug, tag_of, title_of
from .sync import Sync

KEY = "linear"
TEAM_RE = re.compile(r"(?:^|/issue/)([A-Z0-9_]+)-\d+", re.IGNORECASE)
ISSUE_RE = re.compile(r"(?:^|/issue/)([A-Z0-9_]+-\d+)(?:[/?#]|$)", re.IGNORECASE)
PROJECT_RE = re.compile(r"/project/(?:[^/?#]*-)?([0-9a-f]{8,})(?:[/?#]|$)", re.IGNORECASE)
SCHEMA = """
CREATE TABLE IF NOT EXISTS linear_position (id INTEGER PRIMARY KEY CHECK (id = 1), idx INTEGER NOT NULL);
"""
ISSUE_FIELDS = """id identifier title description url createdAt priority priorityLabel
  state { name type } assignee { id name displayName avatarUrl } creator { id name displayName avatarUrl }
  project { name } team { id key } labels(first: 10) { nodes { name } }"""


def author_of(user: Optional[dict]) -> dict:
    user = user or {}
    uid = user.get("id") or user.get("displayName") or user.get("name") or "unknown"
    name = user.get("name") or user.get("displayName") or uid
    handle = user.get("displayName") or slug(name) or uid
    return {"id": f"linear:user:{uid}", "handle": handle, "name": name,
            "avatar": user.get("avatarUrl"), "isBot": user.get("type") not in (None, "user")}


def properties_of(data: dict) -> Tuple[Dict[str, str], List[str], List[str]]:
    """Linear issue properties as board labels, plus keys to unset and prefixes the mirror owns."""
    labels: Dict[str, str] = {}
    unset: List[str] = []
    owns: List[str] = []
    state = data.get("state") or {}
    st = slug(state.get("type") or state.get("name"))
    if st:
        labels["state"] = st
    if data.get("priority") == 0 or data.get("priorityLabel") == "No priority":
        unset.append("priority")
    elif data.get("priorityLabel") and slug(data["priorityLabel"]):
        labels["priority"] = slug(data["priorityLabel"])[:256]
    project = data.get("project")
    if isinstance(project, dict) and project.get("name") and slug(project["name"]):
        labels["project"] = slug(project["name"])[:256]
    elif not project and not data.get("projectId"):
        unset.append("project")
    raw_labels = data.get("labels")
    if isinstance(raw_labels, dict):
        raw_labels = raw_labels.get("nodes")
    if isinstance(raw_labels, list):
        owns.append("tag.")
        for item in raw_labels:
            pair = tag_of("tag", item.get("name") if isinstance(item, dict) else str(item))
            if pair:
                labels[pair[0]] = pair[1]
    assignee = data.get("assignee")
    if isinstance(assignee, dict) and (assignee.get("displayName") or assignee.get("name")):
        owns.append("assignee.")
        pair = tag_of("assignee", assignee.get("displayName") or assignee.get("name"))
        if pair:
            labels[pair[0]] = pair[1]
    elif not assignee and not data.get("assigneeId"):
        owns.append("assignee.")
    return labels, unset, owns


class LinearApi:
    """Linear GraphQL client supporting a static API key/OAuth token or OAuth client credentials."""

    def __init__(self, token: Optional[str] = None, client_id: Optional[str] = None,
                 client_secret: Optional[str] = None, endpoint: str = "https://api.linear.app/graphql",
                 token_url: str = "https://api.linear.app/oauth/token"):
        self.static_token = token
        self.client_id = client_id
        self.client_secret = client_secret
        self.endpoint = endpoint
        self.token_url = token_url
        self.cached: Tuple[float, str] = (0.0, "")

    def auth_header(self) -> str:
        if self.static_token:
            return self.static_token if self.static_token.startswith(("Bearer ", "lin_api_")) else f"Bearer {self.static_token}"
        if self.cached[0] > time.time() + 60:
            return f"Bearer {self.cached[1]}"
        form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.client_id,
                                       "client_secret": self.client_secret, "scope": "read,write,issues:create,comments:create"}).encode()
        req = urllib.request.Request(self.token_url, data=form, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        self.cached = (time.time() + int(data.get("expires_in", 3600)), data["access_token"])
        return f"Bearer {data['access_token']}"

    def query(self, query: str, variables: Optional[dict] = None) -> dict:
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        req = urllib.request.Request(self.endpoint, data=body, method="POST",
                                     headers={"Authorization": self.auth_header(), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            raise BoardError(502, "linear_error", f"Linear API: {err.code} {err.read().decode('utf-8', 'replace')[:200]}") from None
        if data.get("errors"):
            raise BoardError(502, "linear_error", f"Linear API: {data['errors'][0].get('message', 'error')}")
        return data.get("data") or {}


class LinearSync:
    """Two-way mirror of Linear teams and board channels, plus on-demand `sources/linear/read`."""

    def __init__(self, board: Board, sync: Sync, api: LinearApi, webhook_secret: str, teams: Dict[str, str]):
        self.board = board
        self.sync = sync
        self.api = api
        self.secret = webhook_secret.encode()
        self.teams = {k.upper(): v for k, v in teams.items()}
        self.by_board = {v: k.upper() for k, v in teams.items()}
        self.team_ids: Dict[str, str] = {}
        self.issue_urls: Dict[str, str] = {}
        self.bot_user_id: Optional[str] = None
        self.personal_token = bool(api.static_token and api.static_token.startswith("lin_api_"))
        self.principal = Caller("herdctrl:sync:linear", "deployment", "linear", "Linear sync", FULL)
        board.log.db.executescript(SCHEMA)
        sync.register_provider(KEY, self)

    def start(self) -> None:
        try:
            viewer = self.api.query("query { viewer { id } }").get("viewer")
            self.bot_user_id = (viewer or {}).get("id")
        except (BoardError, urllib.error.URLError):
            self.bot_user_id = None
        for channel in set(self.teams.values()):
            self.board.write(lambda path=channel: self.ensure_channel(path))
        with self.board.log.lock:
            self.board.log.db.execute("INSERT OR IGNORE INTO linear_position VALUES (1, ?)", (self.board.log.head(),))
        threading.Thread(target=self.deliver_loop, name="linear-out", daemon=True).start()

    def ensure_channel(self, path: str) -> None:
        if not self.board.log.db.execute("SELECT 1 FROM channels WHERE path=?", (path,)).fetchone():
            idx, _ = self.board.log.append("channel.created", {"channel": path, "by": self.principal.author()})
            self.board.log.touch_channel(path, idx, False, False)

    def team_id_for(self, key: str) -> str:
        key = key.upper()
        if key in self.team_ids:
            return self.team_ids[key]
        data = self.api.query("query($key: String!) { teams(filter: { key: { eq: $key } }) { nodes { id key } } }", {"key": key})
        nodes = (data.get("teams") or {}).get("nodes") or []
        if not nodes:
            raise BoardError(404, "channel_not_found", f"no Linear team {key}")
        self.team_ids[key] = nodes[0]["id"]
        return nodes[0]["id"]

    # ---- provider hooks ---------------------------------------------------------------------

    def locate(self, url: str) -> Optional[dict]:
        found = ISSUE_RE.search(url)
        if not found:
            return None
        identifier = found.group(1).upper()
        row = self.board.log.db.execute(
            "SELECT id, doc FROM messages WHERE root=id AND json_extract(doc, '$.labels.issue')=?", (identifier,)).fetchone()
        if row is None:
            return None
        doc = json.loads(row[1])
        origin = doc.get("origin") or {}
        if origin.get("thread") and origin["thread"].startswith(KEY + ":"):
            return {"thread": origin["thread"][len(KEY) + 1:], "message": origin.get("message", "issue")}
        return None

    def url(self, ext_thread: str, ext_msg: str) -> Optional[str]:
        parts = ext_thread.split(":")
        issue_id = parts[2] if len(parts) >= 3 and parts[0] == KEY else None
        if not issue_id:
            return None
        base = self.issue_urls.get(issue_id)
        if not base:
            return None
        return base if ext_msg == "issue" else f"{base}#comment-{ext_msg}"

    def read(self, target: str, limit: int = 50, after: Optional[str] = None) -> dict:
        """Read a Linear issue, team, or project on demand without storing it on the board."""
        proj = PROJECT_RE.search(target)
        issue = ISSUE_RE.search(target.strip())
        if proj:
            slug_id = proj.group(1)
            data = self.api.query(
                f"query($id: String!, $first: Int!, $after: String) {{ project(id: $id) {{ id name issues(first: $first, after: $after) {{ nodes {{ {ISSUE_FIELDS} }} pageInfo {{ hasNextPage endCursor }} }} }} }}",
                {"id": slug_id, "first": min(limit, 100), "after": after})
            project = data.get("project")
            if not project:
                raise BoardError(404, "channel_not_found", f"no Linear project {slug_id}")
            conn = project.get("issues") or {}
            return {"channel": f"project:{project['id']}", "name": project.get("name"), "thread": None,
                    "messages": [self.format_issue_read(i) for i in conn.get("nodes") or []],
                    "more": bool((conn.get("pageInfo") or {}).get("hasNextPage")),
                    "next": (conn.get("pageInfo") or {}).get("endCursor")}
        if issue:
            ident = issue.group(1).upper()
            data = self.api.query(
                f"query($id: String!, $first: Int!, $after: String) {{ issue(id: $id) {{ {ISSUE_FIELDS} comments(first: $first, after: $after) {{ nodes {{ id body createdAt user {{ id name displayName }} }} pageInfo {{ hasNextPage endCursor }} }} }} }}",
                {"id": ident, "first": min(limit, 100), "after": after})
            found = data.get("issue")
            if not found:
                raise BoardError(404, "channel_not_found", f"no Linear issue {ident}")
            team_key = (found.get("team") or {}).get("key") or ident.split("-")[0]
            comments = found.get("comments") or {}
            msgs = [self.format_issue_read(found)] + [
                {"id": c["id"], "thread": f"{team_key}:{found['id']}",
                 "author": ((c.get("user") or {}).get("name") or (c.get("user") or {}).get("displayName") or "someone")[:256],
                 "text": (c.get("body") or "")[:10_000], "createdAt": c.get("createdAt"), "replies": 0, "files": []}
                for c in (comments.get("nodes") or [])]
            return {"channel": team_key, "name": ident, "thread": f"{team_key}:{found['id']}", "messages": msgs,
                    "more": bool((comments.get("pageInfo") or {}).get("hasNextPage")),
                    "next": (comments.get("pageInfo") or {}).get("endCursor")}
        if re.match(r"^[A-Z0-9_]+$", target.strip(), re.IGNORECASE):
            team_key = target.strip().upper()
            data = self.api.query(
                f"query($key: String!, $first: Int!, $after: String) {{ teams(filter: {{ key: {{ eq: $key }} }}) {{ nodes {{ id key name issues(first: $first, after: $after) {{ nodes {{ {ISSUE_FIELDS} }} pageInfo {{ hasNextPage endCursor }} }} }} }} }}",
                {"key": team_key, "first": min(limit, 100), "after": after})
            nodes = (data.get("teams") or {}).get("nodes") or []
            if not nodes:
                raise BoardError(404, "channel_not_found", f"no Linear team {team_key}")
            conn = nodes[0].get("issues") or {}
            return {"channel": team_key, "name": nodes[0].get("name"), "thread": None,
                    "messages": [self.format_issue_read(i) for i in conn.get("nodes") or []],
                    "more": bool((conn.get("pageInfo") or {}).get("hasNextPage")),
                    "next": (conn.get("pageInfo") or {}).get("endCursor")}
        raise BoardError(400, "invalid_target", f"can't read {target} from Linear: name a team (ENG), issue (ENG-123), or project URL")

    @staticmethod
    def format_issue_read(issue: dict) -> dict:
        team_key = (issue.get("team") or {}).get("key") or (issue.get("identifier") or "LINEAR").split("-")[0]
        props = [p for p in ((issue.get("state") or {}).get("name"),
                             issue.get("priorityLabel") if issue.get("priority") else None,
                             f"assigned to {(issue.get('assignee') or {}).get('name')}" if issue.get("assignee") else "unassigned") if p]
        head = f"**{issue.get('identifier', '')}: {issue.get('title', '')}** — {' · '.join(props)}"
        body = "\n".join(p for p in (head, issue.get("url"), (issue.get("description") or "").strip()[:1500]) if p)
        who = (issue.get("creator") or {}).get("name") or "someone"
        return {"id": issue["id"], "thread": f"{team_key}:{issue['id']}", "author": who[:256],
                "text": body[:10_000], "createdAt": issue.get("createdAt"), "replies": 0, "files": []}

    # ---- inbound webhooks -------------------------------------------------------------------

    def verify(self, headers: dict, body: bytes) -> None:
        sig = headers.get("linear-signature", "")
        expected = hmac.new(self.secret, body, hashlib.sha256).hexdigest()
        if not sig or not hmac.compare_digest(expected, sig):
            raise BoardError(401, "unauthorized", "Linear webhook signature doesn't match")

    def webhook(self, headers: dict, body: bytes) -> dict:
        self.verify(headers, body)
        payload = json.loads(body) if body else {}
        try:
            self.inbound(payload)
        except BoardError as error:
            print(f"linear event not imported: {error.code}: {error.message}", flush=True)
        return {"ok": True}

    def root_for(self, ext_thread: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?", (ext_thread,)).fetchone()
        found = self.sync.thread_row(row[0]) if row else None
        return self.board.log.message(found["root"]) if found else None

    def format_issue_text(self, data: dict, url: Optional[str]) -> str:
        ident = data.get("identifier") or data.get("id", "")
        parts = [f"**{ident}: {data.get('title', '')}**"]
        if url or data.get("url"):
            parts.append(url or data["url"])
        desc = (data.get("description") or "").strip()
        if desc:
            parts.append("")
            parts.append(desc)
        return "\n".join(parts)[:10_000]

    def ensure_issue_root(self, team_key: str, issue_id: str, channel: str, data: Optional[dict] = None,
                          url: Optional[str] = None, actor: Optional[dict] = None) -> dict:
        ext_thread = f"{KEY}:{team_key}:{issue_id}"
        existing = self.root_for(ext_thread)
        if existing is not None:
            return existing
        if data is None:
            res = self.api.query(f"query($id: String!) {{ issue(id: $id) {{ {ISSUE_FIELDS} }} }}", {"id": issue_id})
            data = res.get("issue") or {"id": issue_id, "identifier": issue_id, "title": "Linear issue"}
        issue_url = url or data.get("url")
        if issue_url:
            self.issue_urls[issue_id] = issue_url
        labels, _, _ = properties_of(data)
        if data.get("identifier"):
            labels["issue"] = data["identifier"].lower()
        made = self.sync.import_write(self.principal, {
            "op": "post", "author": author_of(actor or data.get("creator")), "from": KEY, "channel": channel,
            "text": self.format_issue_text(data, issue_url), "labels": labels,
            "origin": {"channel": f"{KEY}:{team_key}", "thread": ext_thread, "subthread": None, "message": "issue", "context": None},
            "id": f"linear:issue:{issue_id}",
        })
        return self.board.log.message(int(made["message"]))

    def inbound(self, payload: dict) -> None:
        kind, action, data = payload.get("type"), payload.get("action"), payload.get("data") or {}
        actor = payload.get("actor")
        if kind == "Issue":
            team_key = ((data.get("team") or {}).get("key") or (TEAM_RE.search(data.get("identifier") or payload.get("url") or "") or [None, ""])[1]).upper()
            channel = self.teams.get(team_key)
            if not channel or not data.get("id"):
                return
            ext_thread = f"{KEY}:{team_key}:{data['id']}"
            if payload.get("url") or data.get("url"):
                self.issue_urls[data["id"]] = payload.get("url") or data["url"]
            if action == "create":
                if not self.personal_token and self.bot_user_id and data.get("creatorId") == self.bot_user_id:
                    return
                if self.root_for(ext_thread) is not None:
                    return
                self.ensure_issue_root(team_key, data["id"], channel, data, payload.get("url"), actor)
            elif action == "update":
                root = self.root_for(ext_thread)
                if root is None:
                    return
                updated = payload.get("updatedFrom") or {}
                if "title" in updated or "description" in updated:
                    self.sync.import_write(self.principal, {
                        "op": "edit", "author": author_of(actor), "from": KEY,
                        "message": str(root["id"]), "text": self.format_issue_text(data, payload.get("url")),
                    })
                labels, unset, owns = properties_of(data)
                current = root["labels"]
                to_unset = list(unset) + [k for k in current if any(k.startswith(p) for p in owns) and k not in labels]
                changes = {k: v for k, v in labels.items() if current.get(k) != v}
                removes = [k for k in dict.fromkeys(to_unset) if k in current and k not in labels]
                if changes or removes:
                    self.sync.import_write(self.principal, {
                        "op": "labels", "author": author_of(actor), "from": KEY,
                        "message": str(root["id"]), "set": changes, "unset": removes,
                    })
            elif action == "remove":
                root = self.root_for(ext_thread)
                if root is not None:
                    self.sync.import_write(self.principal, {
                        "op": "labels", "author": author_of(actor), "from": KEY,
                        "message": str(root["id"]), "set": {"state": "canceled"}, "unset": [],
                    })
        elif kind == "Comment":
            user = data.get("user") or actor
            if not self.personal_token and self.bot_user_id and (user or {}).get("id") == self.bot_user_id:
                return
            issue = data.get("issue") or {}
            issue_id = data.get("issueId") or issue.get("id")
            team_match = TEAM_RE.search(issue.get("identifier") or payload.get("url") or "")
            team_key = team_match.group(1).upper() if team_match else None
            channel = self.teams.get(team_key or "")
            if not channel or not issue_id or not data.get("id"):
                return
            ext_thread = f"{KEY}:{team_key}:{issue_id}"
            cid = str(data["id"])
            origin = {"channel": f"{KEY}:{team_key}", "thread": ext_thread, "subthread": None, "message": cid, "context": None}
            if action == "create":
                if self.board.log.db.execute("SELECT 1 FROM sync_external_messages WHERE thread=? AND ext=?",
                                             (ext_thread, cid)).fetchone():
                    return
                root = self.ensure_issue_root(team_key, issue_id, channel)
                re_target = str(root["id"])
                if data.get("parentId"):
                    parent = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                                       (ext_thread, str(data["parentId"]))).fetchone()
                    if parent:
                        re_target = str(parent[0])
                self.sync.import_write(self.principal, {
                    "op": "post", "author": author_of(user), "from": KEY, "re": re_target,
                    "text": (data.get("body") or "").strip() or "(empty comment)",
                    "origin": origin, "id": f"linear:comment:{cid}",
                })
            elif action == "update":
                self.sync.import_write(self.principal, {
                    "op": "edit", "author": author_of(user), "from": KEY,
                    "origin": {"thread": ext_thread, "message": cid},
                    "text": (data.get("body") or "").strip() or "(empty comment)",
                })
            elif action == "remove":
                self.sync.import_write(self.principal, {
                    "op": "delete", "author": author_of(user), "from": KEY,
                    "origin": {"thread": ext_thread, "message": cid},
                })

    # ---- outbound delivery (board / Slack -> Linear) ----------------------------------------

    def deliver_loop(self) -> None:
        while True:
            try:
                delivered = self.deliver_once()
            except Exception as error:
                print(f"linear delivery failed: {type(error).__name__}: {error}", flush=True)
                delivered = 0
            if not delivered:
                with self.board.log.lock:
                    self.board.log.changed.wait(5.0)

    def deliver_once(self) -> int:
        position = self.board.log.db.execute("SELECT idx FROM linear_position WHERE id=1").fetchone()[0]
        rows = self.board.log.events(position, 100)
        actors = self.board.log.actors()
        for row in rows:
            self.deliver(row, actors)
            with self.board.log.lock:
                self.board.log.db.execute("UPDATE linear_position SET idx=? WHERE id=1", (row["idx"],))
        return len(rows)

    def linear_target(self, message: dict) -> Optional[str]:
        row = self.sync.thread_row(message["thread"])
        for target in (row["targets"] if row else []):
            if target.startswith(KEY + ":"):
                return row["external"].get(target) or target
        team = self.by_board.get(message["channel"])
        return f"{KEY}:{team}" if team else None

    def deliver(self, row, actors: Dict[str, dict]) -> None:
        if not row["snapshot"]:
            return
        message = json.loads(row["snapshot"])
        payload = json.loads(row["payload"])
        if message.get("noSync") or payload.get("from") == KEY:
            return
        ext_thread = self.linear_target(message)
        if not ext_thread:
            return
        parts = ext_thread.split(":")
        team_key = parts[1].upper()
        issue_id = parts[2] if len(parts) >= 3 else None
        copy_row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                             (message["id"], ext_thread)).fetchone()
        copy = json.loads(copy_row[0]) if copy_row else None
        author = actors.get(message["by"]["actor"], {})
        name = author.get("name") or message["by"]["actor"]
        if author.get("via"):
            name = f"{name} via {author['via']['name']}"
        formatted = f"**{name}**: {message['text']}"
        kind = row["type"]

        if kind == "message.posted":
            if copy is not None:
                return
            if issue_id is None and message["re"] is None:
                res = self.api.query(
                    "mutation($teamId: String!, $title: String!, $description: String!) { issueCreate(input: { teamId: $teamId, title: $title, description: $description }) { issue { id identifier url } } }",
                    {"teamId": self.team_id_for(team_key), "title": title_of(message["text"]), "description": formatted})
                created = (res.get("issueCreate") or {}).get("issue") or {}
                new_id = created["id"]
                if created.get("url"):
                    self.issue_urls[new_id] = created["url"]
                new_thread = f"{KEY}:{team_key}:{new_id}"
                self.record_copy(message["id"], new_thread, new_thread, "issue", attach=True)
                return
            if issue_id is None:
                return
            res = self.api.query(
                "mutation($issueId: String!, $body: String!) { commentCreate(input: { issueId: $issueId, body: $body }) { comment { id } } }",
                {"issueId": issue_id, "body": formatted})
            cid = ((res.get("commentCreate") or {}).get("comment") or {})["id"]
            self.record_copy(message["id"], ext_thread, ext_thread, cid)
        elif kind == "message.edited" and copy is not None:
            if copy["message"] == "issue" and issue_id:
                self.api.query("mutation($id: String!, $description: String!) { issueUpdate(id: $id, input: { description: $description }) { success } }",
                               {"id": issue_id, "description": formatted})
            else:
                self.api.query("mutation($id: String!, $body: String!) { commentUpdate(id: $id, input: { body: $body }) { success } }",
                               {"id": copy["message"], "body": formatted})
        elif kind == "message.deleted" and copy is not None and copy["message"] != "issue":
            self.api.query("mutation($id: String!) { commentDelete(id: $id) { success } }", {"id": copy["message"]})
        elif kind == "reaction.added" and copy is not None and copy["message"] != "issue":
            self.api.query("mutation($commentId: String!, $emoji: String!) { reactionCreate(input: { commentId: $commentId, emoji: $emoji }) { success } }",
                           {"commentId": copy["message"], "emoji": payload.get("emoji", "")})

    def record_copy(self, message_id: int, target: str, ext_thread: str, ext_msg: str, attach: bool = False) -> None:
        def run():
            fresh = self.board.log.message(message_id)
            if fresh is None:
                return
            self.sync.copy(message_id, target, {"thread": ext_thread, "message": ext_msg})
            if attach:
                self.sync.attach(fresh["thread"], fresh["id"], fresh["channel"], ext_thread, ext_thread)
            self.board.apply("message.synced", {"id": fresh["id"], "thread": fresh["thread"], "target": target,
                                                "external": {"thread": ext_thread, "message": ext_msg}}, fresh)
        self.board.write(run)
