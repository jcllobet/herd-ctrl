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
from .sync import Sync

KEY = "github"
SLUG_RE = re.compile(r"[^a-z0-9._-]+")
GITHUB_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(pull|issues)/(\d+)(?:#(issuecomment|discussion_r)-(\d+))?"
)
REACTION_MAP = {"thumbs_up": "+1", "+1": "+1", "thumbs_down": "-1", "-1": "-1", "laugh": "laugh",
                "tada": "hooray", "hooray": "hooray", "confused": "confused", "heart": "heart",
                "rocket": "rocket", "eyes": "eyes"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS github_position (id INTEGER PRIMARY KEY CHECK (id = 1), idx INTEGER NOT NULL);
"""


def slug(value: Optional[str]) -> str:
    return SLUG_RE.sub("-", (value or "").lower()).strip("-._")


def tag_of(prefix: str, value: Optional[str]) -> Optional[Tuple[str, str]]:
    clean = slug(value)
    if not clean:
        return None
    key = f"{prefix}.{clean}"[:64]
    return key, (value or clean)[:256]


def tags_of(item: dict) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for label in item.get("labels") or []:
        pair = tag_of("tag", label.get("name") if isinstance(label, dict) else str(label))
        if pair:
            out[pair[0]] = pair[1]
    for user in item.get("assignees") or []:
        pair = tag_of("assignee", user.get("login") if isinstance(user, dict) else str(user))
        if pair:
            out[pair[0]] = pair[1]
    return out


def author_of(user: Optional[dict]) -> dict:
    user = user or {}
    login = user.get("login") or "unknown"
    return {"id": f"github:user:{user.get('id', login)}", "handle": login, "name": login,
            "avatar": user.get("avatar_url"), "isBot": user.get("type") == "Bot"}


def title_of(markdown: str) -> str:
    line = next((l.strip() for l in (markdown or "").splitlines() if l.strip()), "")
    line = re.sub(r"^[#>\s]+", "", re.sub(r"\*\*|__|`" , "", line)).strip()
    return re.sub(r"\s+", " ", line)[:255] or "Untitled"


class GitHubApi:
    """GitHub REST API client using a static token or GitHub App installation tokens."""

    def __init__(self, token: Optional[str] = None, app_id: Optional[str] = None, private_key: Optional[str] = None,
                 installation_id: Optional[int] = None, base: str = "https://api.github.com"):
        self.static_token = token
        self.app_id = app_id
        self.private_key = private_key
        self.installation_id = installation_id
        self.base = base.rstrip("/")
        self.cached: Tuple[float, str] = (0.0, "")

    def token(self) -> str:
        if self.static_token:
            return self.static_token
        if self.cached[0] > time.time() + 60:
            return self.cached[1]
        import jwt
        now = int(time.time())
        assertion = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)},
                               self.private_key, algorithm="RS256")
        req = urllib.request.Request(
            f"{self.base}/app/installations/{self.installation_id}/access_tokens", method="POST", data=b"{}",
            headers={"Authorization": f"Bearer {assertion}", "Accept": "application/vnd.github+json",
                     "User-Agent": "herdctrl-board"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        self.cached = (time.time() + 3000, data["token"])
        return data["token"]

    def call(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self.token()}", "Accept": "application/vnd.github+json",
                   "User-Agent": "herdctrl-board"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:300]
            raise BoardError(502, "github_error", f"GitHub {method} {path}: {err.code} {detail}") from None


class GitHubSync:
    """Two-way mirror of GitHub PRs and issues into board channels; flows cleanly into Slack when channels overlap."""

    def __init__(self, board: Board, sync: Sync, api: GitHubApi, webhook_secret: str,
                 repos: Dict[str, str], bot_user_id: Optional[int] = None):
        self.board = board
        self.sync = sync
        self.api = api
        self.secret = webhook_secret.encode()
        self.repos = {k.lower(): v for k, v in repos.items()}
        self.by_board = {v: k.lower() for k, v in repos.items()}
        self.bot_user_id = bot_user_id
        self.principal = Caller("herdctrl:sync:github", "deployment", "github", "GitHub sync", FULL)
        board.log.db.executescript(SCHEMA)
        sync.register_provider(KEY, self)

    def start(self) -> None:
        for channel in set(self.repos.values()):
            self.board.write(lambda path=channel: self.ensure_channel(path))
        with self.board.log.lock:
            self.board.log.db.execute("INSERT OR IGNORE INTO github_position VALUES (1, ?)", (self.board.log.head(),))
        threading.Thread(target=self.deliver_loop, name="github-out", daemon=True).start()

    def ensure_channel(self, path: str) -> None:
        if not self.board.log.db.execute("SELECT 1 FROM channels WHERE path=?", (path,)).fetchone():
            idx, _ = self.board.log.append("channel.created", {"channel": path, "by": self.principal.author()})
            self.board.log.touch_channel(path, idx, False, False)

    # ---- provider hooks ---------------------------------------------------------------------

    def locate(self, url: str) -> Optional[dict]:
        found = GITHUB_URL.match(url.strip())
        if not found:
            return None
        repo, kind, num, comment_kind, comment_id = found.groups()
        thread = f"{repo.lower()}:issue:{num}" if kind == "issues" else f"{repo.lower()}:{num}"
        if comment_id:
            prefix = "review:" if comment_kind == "discussion_r" else ""
            return {"thread": thread, "message": f"{prefix}{comment_id}"}
        return {"thread": thread, "message": "root"}

    def url(self, ext_thread: str, ext_msg: str) -> Optional[str]:
        parts = ext_thread.split(":")
        if len(parts) < 3 or parts[0] != KEY:
            return None
        repo = parts[1]
        if parts[2] == "issue" and len(parts) >= 4:
            base = f"https://github.com/{repo}/issues/{parts[3]}"
            return base if ext_msg == "root" else f"{base}#issuecomment-{ext_msg}"
        base = f"https://github.com/{repo}/pull/{parts[2]}"
        if ext_msg == "root":
            return base
        if ext_msg.startswith("review:"):
            return f"{base}#discussion_r{ext_msg[7:]}"
        return f"{base}#issuecomment-{ext_msg}"

    # ---- inbound webhooks -------------------------------------------------------------------

    def verify(self, headers: dict, body: bytes) -> None:
        sig = headers.get("x-hub-signature-256", "")
        expected = "sha256=" + hmac.new(self.secret, body, hashlib.sha256).hexdigest()
        if not sig or not hmac.compare_digest(expected, sig):
            raise BoardError(401, "unauthorized", "GitHub webhook signature doesn't match")

    def webhook(self, headers: dict, body: bytes) -> dict:
        self.verify(headers, body)
        event_name = headers.get("x-github-event", "")
        payload = json.loads(body) if body else {}
        if event_name == "ping":
            return {"ok": True}
        try:
            self.inbound(event_name, payload)
        except BoardError as error:
            print(f"github event not imported: {error.code}: {error.message}", flush=True)
        return {"ok": True}

    def is_ours(self, user: Optional[dict]) -> bool:
        return bool(self.bot_user_id and user and user.get("id") == self.bot_user_id)

    def thread_key(self, repo: str, number: int, is_issue: bool = False) -> str:
        return f"{KEY}:{repo.lower()}:issue:{number}" if is_issue else f"{KEY}:{repo.lower()}:{number}"

    def root_for(self, ext_thread: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?", (ext_thread,)).fetchone()
        found = self.sync.thread_row(row[0]) if row else None
        return self.board.log.message(found["root"]) if found else None

    def ensure_root(self, repo: str, number: int, is_issue: bool, channel: str, item: Optional[dict] = None) -> dict:
        ext_thread = self.thread_key(repo, number, is_issue)
        existing = self.root_for(ext_thread)
        if existing is not None:
            return existing
        if item is None:
            owner, name = repo.split("/", 1)
            item = self.api.call("GET", f"/repos/{owner}/{name}/{'issues' if is_issue else 'pulls'}/{number}")
        prefix = f"Issue #{number}" if is_issue else f"PR #{number}"
        title = f"**{prefix}: {item.get('title', '')}**\n{item.get('html_url', '')}".strip()
        state = ("merged" if item.get("merged") else "draft" if item.get("draft") else item.get("state", "open"))
        labels = {("issue" if is_issue else "pr"): f"{repo}#{number}", "state": state, **tags_of(item)}
        sha = (item.get("head") or {}).get("sha")
        if sha:
            labels["head"] = sha
        made = self.sync.import_write(self.principal, {
            "op": "post", "author": author_of(item.get("user")), "from": KEY, "channel": channel,
            "text": title, "labels": labels,
            "origin": {"channel": f"{KEY}:{repo.lower()}:{'issues' if is_issue else 'pulls'}",
                       "thread": ext_thread, "subthread": None, "message": "root", "context": None},
            "id": f"github:root:{ext_thread}",
        })
        return self.board.log.message(int(made["message"]))

    def reconcile_labels(self, root: dict, sender: Optional[dict], set_labels: Dict[str, str],
                         unset_keys: List[str], owned_prefixes: List[str]) -> None:
        current = root["labels"]
        to_unset = list(unset_keys)
        for key in list(current):
            if any(key.startswith(p) for p in owned_prefixes) and key not in set_labels:
                to_unset.append(key)
        changes = {k: v for k, v in set_labels.items() if current.get(k) != v}
        removes = [k for k in dict.fromkeys(to_unset) if k in current and k not in set_labels]
        if changes or removes:
            self.sync.import_write(self.principal, {
                "op": "labels", "author": author_of(sender), "from": KEY,
                "message": str(root["id"]), "set": changes, "unset": removes,
            })

    def inbound(self, event_name: str, body: dict) -> None:
        repo = (body.get("repository") or {}).get("full_name")
        if not repo or repo.lower() not in self.repos:
            return
        channel = self.repos[repo.lower()]
        action = body.get("action", "")
        sender = body.get("sender")

        if event_name == "pull_request":
            pr = body.get("pull_request") or {}
            number = pr.get("number")
            if not number:
                return
            create = action in ("opened", "ready_for_review", "reopened")
            root = self.ensure_root(repo, number, False, channel, pr) if create else self.root_for(self.thread_key(repo, number))
            if root is None:
                return
            if action == "edited" and (body.get("changes") or {}).get("title"):
                text = f"**PR #{number}: {pr.get('title', '')}**\n{pr.get('html_url', '')}".strip()
                self.sync.import_write(self.principal, {"op": "edit", "author": author_of(sender), "from": KEY,
                                                        "message": str(root["id"]), "text": text})
            set_labels = tags_of(pr)
            owned = (["tag."] if "labels" in pr else []) + (["assignee."] if "assignees" in pr else [])
            sha = (pr.get("head") or {}).get("sha")
            if sha:
                set_labels["head"] = sha
            if action in ("opened", "ready_for_review", "reopened"):
                set_labels["state"] = "draft" if pr.get("draft") else "open"
            elif action == "converted_to_draft":
                set_labels["state"] = "draft"
            elif action == "closed":
                set_labels["state"] = "merged" if pr.get("merged") else "closed"
            elif action == "synchronize":
                owned.append("ci.")
            self.reconcile_labels(root, sender, set_labels, [], owned)
            if action in ("closed", "reopened"):
                verb = "merged" if action == "closed" and pr.get("merged") else action
                self.post_lifecycle_reply(root, repo, number, False, sender, f"{verb} by {(sender or {}).get('login', 'someone')}",
                                          f"pr:{action}:{body.get('after') or time.time_ns()}")

        elif event_name == "pull_request_review":
            pr = body.get("pull_request") or {}
            review = body.get("review") or {}
            number = pr.get("number")
            if not number:
                return
            root = self.root_for(self.thread_key(repo, number))
            if root is None:
                return
            if action == "dismissed":
                self.reconcile_labels(root, sender, {}, ["review"], [])
            elif action == "submitted":
                state = (review.get("state") or "").lower()
                verdict = {"approved": "approved", "changes_requested": "changes requested"}.get(state)
                if state in ("approved", "changes_requested"):
                    self.reconcile_labels(root, sender, {"review": state}, [], [])
                parts = [f"{verdict} by {(sender or {}).get('login', 'someone')}" if verdict else None,
                         (review.get("body") or "").strip() or None]
                text = "\n\n".join(p for p in parts if p)
                if text:
                    self.post_lifecycle_reply(root, repo, number, False, review.get("user") or sender, text,
                                              f"review:{review.get('id')}")

        elif event_name == "issues":
            issue = body.get("issue") or {}
            number = issue.get("number")
            if not number:
                return
            create = action in ("opened", "reopened")
            root = self.ensure_root(repo, number, True, channel, issue) if create else self.root_for(self.thread_key(repo, number, True))
            if root is None:
                return
            if action == "edited" and (body.get("changes") or {}).get("title"):
                text = f"**Issue #{number}: {issue.get('title', '')}**\n{issue.get('html_url', '')}".strip()
                self.sync.import_write(self.principal, {"op": "edit", "author": author_of(sender), "from": KEY,
                                                        "message": str(root["id"]), "text": text})
            set_labels = tags_of(issue)
            owned = (["tag."] if "labels" in issue else []) + (["assignee."] if "assignees" in issue else [])
            if action in ("opened", "reopened"):
                set_labels["state"] = "open"
            elif action == "closed":
                set_labels["state"] = "closed"
            self.reconcile_labels(root, sender, set_labels, [], owned)
            if action in ("closed", "reopened"):
                self.post_lifecycle_reply(root, repo, number, True, sender, f"{action} by {(sender or {}).get('login', 'someone')}",
                                          f"issue:{action}:{time.time_ns()}")

        elif event_name in ("issue_comment", "pull_request_review_comment"):
            comment = body.get("comment") or {}
            if self.is_ours(comment.get("user")):
                return
            is_review = event_name == "pull_request_review_comment"
            issue = body.get("issue") or {}
            pr = body.get("pull_request") or {}
            number = pr.get("number") if is_review else issue.get("number")
            if not number:
                return
            is_issue = not is_review and "pull_request" not in issue
            ext_thread = self.thread_key(repo, number, is_issue)
            ext_id = f"review:{comment['id']}" if is_review else str(comment["id"])
            origin = {"channel": f"{KEY}:{repo.lower()}:{'issues' if is_issue else 'pulls'}",
                      "thread": ext_thread, "subthread": None, "message": ext_id, "context": None}
            if action == "created":
                if self.board.log.db.execute("SELECT 1 FROM sync_external_messages WHERE thread=? AND ext=?",
                                             (ext_thread, ext_id)).fetchone():
                    return
                root = self.ensure_root(repo, number, is_issue, channel, pr if is_review else (None if not is_issue else issue))
                re_target = str(root["id"])
                if is_review and comment.get("in_reply_to_id"):
                    parent = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE thread=? AND ext=?",
                                                       (ext_thread, f"review:{comment['in_reply_to_id']}")).fetchone()
                    if parent:
                        re_target = str(parent[0])
                text = (comment.get("body") or "").strip() or "(empty comment)"
                if is_review and comment.get("path") and not comment.get("in_reply_to_id"):
                    line = comment.get("line") or comment.get("original_line")
                    loc = f"`{comment['path']}:{line}`" if line else f"`{comment['path']}`"
                    text = f"{loc}\n\n{text}"
                self.sync.import_write(self.principal, {
                    "op": "post", "author": author_of(comment.get("user")), "from": KEY,
                    "re": re_target, "text": text, "origin": origin, "id": f"github:{ext_thread}:{ext_id}",
                })
            elif action == "edited":
                text = (comment.get("body") or "").strip() or "(empty comment)"
                self.sync.import_write(self.principal, {
                    "op": "edit", "author": author_of(comment.get("user")), "from": KEY,
                    "origin": {"thread": ext_thread, "message": ext_id}, "text": text,
                })
            elif action == "deleted":
                self.sync.import_write(self.principal, {
                    "op": "delete", "author": author_of(comment.get("user")), "from": KEY,
                    "origin": {"thread": ext_thread, "message": ext_id},
                })

        elif event_name == "workflow_run" and action == "completed":
            run = body.get("workflow_run") or {}
            wf_key = tag_of("ci", run.get("name") or "ci")
            conclusion = slug(run.get("conclusion") or "unknown")
            for pr in run.get("pull_requests") or []:
                number = pr.get("number")
                root = self.root_for(self.thread_key(repo, number)) if number else None
                if root is None or wf_key is None:
                    continue
                self.reconcile_labels(root, sender, {wf_key[0]: conclusion}, [], [])
                if conclusion not in ("success", "skipped", "neutral"):
                    url = run.get("html_url", "")
                    text = f"CI `{run.get('name', 'workflow')}` {conclusion}" + (f" — {url}" if url else "")
                    self.post_lifecycle_reply(root, repo, number, False, sender, text, f"ci:{run.get('id')}")

    def post_lifecycle_reply(self, root: dict, repo: str, number: int, is_issue: bool,
                             user: Optional[dict], text: str, key_id: str) -> None:
        ext_thread = self.thread_key(repo, number, is_issue)
        self.sync.import_write(self.principal, {
            "op": "post", "author": author_of(user), "from": KEY, "re": str(root["id"]), "text": text,
            "origin": {"channel": f"{KEY}:{repo.lower()}:{'issues' if is_issue else 'pulls'}",
                       "thread": ext_thread, "subthread": None, "message": f"life:{key_id}", "context": None},
            "id": f"github:life:{ext_thread}:{key_id}",
        })

    # ---- outbound delivery (board / Slack -> GitHub) ----------------------------------------

    def deliver_loop(self) -> None:
        while True:
            try:
                delivered = self.deliver_once()
            except Exception as error:
                print(f"github delivery failed: {type(error).__name__}: {error}", flush=True)
                delivered = 0
            if not delivered:
                with self.board.log.lock:
                    self.board.log.changed.wait(5.0)

    def deliver_once(self) -> int:
        position = self.board.log.db.execute("SELECT idx FROM github_position WHERE id=1").fetchone()[0]
        rows = self.board.log.events(position, 100)
        actors = self.board.log.actors()
        for row in rows:
            self.deliver(row, actors)
            with self.board.log.lock:
                self.board.log.db.execute("UPDATE github_position SET idx=? WHERE id=1", (row["idx"],))
        return len(rows)

    def github_target(self, message: dict) -> Optional[str]:
        row = self.sync.thread_row(message["thread"])
        for target in (row["targets"] if row else []):
            if target.startswith(KEY + ":"):
                return row["external"].get(target) or target
        return None

    def deliver(self, row, actors: Dict[str, dict]) -> None:
        if not row["snapshot"]:
            return
        message = json.loads(row["snapshot"])
        payload = json.loads(row["payload"])
        if message.get("noSync") or payload.get("from") == KEY:
            return
        ext_thread = self.github_target(message)
        if not ext_thread:
            return
        parts = ext_thread.split(":")
        if len(parts) < 2 or "/" not in parts[1]:
            return
        owner, repo = parts[1].split("/", 1)
        kind = row["type"]
        copy_row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                             (message["id"], ext_thread)).fetchone()
        copy = json.loads(copy_row[0]) if copy_row else None
        author = actors.get(message["by"]["actor"], {})
        name = author.get("name") or message["by"]["actor"]
        if author.get("via"):
            name = f"{name} via {author['via']['name']}"
        formatted = f"**{name}**: {message['text']}"

        if kind == "message.posted":
            if copy is not None:
                return
            if len(parts) == 2 and message["re"] is None:
                created = self.api.call("POST", f"/repos/{owner}/{repo}/issues",
                                        {"title": title_of(message["text"]), "body": formatted})
                num = created["number"]
                new_thread = self.thread_key(f"{owner}/{repo}", num, True)
                self.record_copy(message["id"], ext_thread, new_thread, "root", attach=True)
                return
            number = int(parts[3]) if parts[2] == "issue" else int(parts[2])
            reply_to = message.get("replyTo")
            parent_review = None
            if reply_to is not None:
                parent_row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                                       (reply_to, ext_thread)).fetchone()
                if parent_row:
                    pm = json.loads(parent_row[0]).get("message", "")
                    if pm.startswith("review:"):
                        parent_review = int(pm[7:])
            if parent_review is not None:
                sent = self.api.call("POST", f"/repos/{owner}/{repo}/pulls/{number}/comments/{parent_review}/replies",
                                     {"body": formatted})
                ext_id = f"review:{sent['id']}"
            else:
                sent = self.api.call("POST", f"/repos/{owner}/{repo}/issues/{number}/comments", {"body": formatted})
                ext_id = str(sent["id"])
            self.record_copy(message["id"], ext_thread, ext_thread, ext_id)
        elif kind == "message.edited" and copy is not None and copy["message"] != "root":
            cid = copy["message"]
            if cid.startswith("review:"):
                self.api.call("PATCH", f"/repos/{owner}/{repo}/pulls/comments/{cid[7:]}", {"body": formatted})
            else:
                self.api.call("PATCH", f"/repos/{owner}/{repo}/issues/comments/{cid}", {"body": formatted})
        elif kind == "message.deleted" and copy is not None and copy["message"] != "root":
            cid = copy["message"]
            if cid.startswith("review:"):
                self.api.call("DELETE", f"/repos/{owner}/{repo}/pulls/comments/{cid[7:]}")
            else:
                self.api.call("DELETE", f"/repos/{owner}/{repo}/issues/comments/{cid}")
        elif kind == "reaction.added" and copy is not None:
            gh_emoji = REACTION_MAP.get(payload.get("emoji", ""))
            if not gh_emoji:
                return
            cid = copy["message"]
            if cid == "root":
                number = int(parts[3]) if parts[2] == "issue" else int(parts[2])
                self.api.call("POST", f"/repos/{owner}/{repo}/issues/{number}/reactions", {"content": gh_emoji})
            elif cid.startswith("review:"):
                self.api.call("POST", f"/repos/{owner}/{repo}/pulls/comments/{cid[7:]}/reactions", {"content": gh_emoji})
            else:
                self.api.call("POST", f"/repos/{owner}/{repo}/issues/comments/{cid}/reactions", {"content": gh_emoji})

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
