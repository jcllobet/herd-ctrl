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
from typing import Callable, Dict, List, Optional

from .access import FULL
from .board import Board, Caller
from .errors import BoardError
from .sync import Sync

KEY = "slack"
SKEW_SECONDS = 300
USER_TTL = 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS slack_position (id INTEGER PRIMARY KEY CHECK (id = 1), idx INTEGER NOT NULL);
"""


class SlackApi:
    """The few Slack Web API methods the sync calls, with the bot token."""

    def __init__(self, token: str, base: str = "https://slack.com/api/"):
        self.token = token
        self.base = base

    def call(self, method: str, **params) -> dict:
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        request = urllib.request.Request(self.base + method, data=data, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.loads(response.read())
        if not answer.get("ok"):
            raise BoardError(502, "slack_error", f"Slack {method}: {answer.get('error', 'failed')}")
        return answer

    def get(self, method: str, **params) -> dict:
        url = self.base + method + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.loads(response.read())
        if not answer.get("ok"):
            raise BoardError(502, "slack_error", f"Slack {method}: {answer.get('error', 'failed')}")
        return answer


def to_slack(text: str, actors: Dict[str, dict]) -> str:
    """Board markdown as Slack mrkdwn: a Slack user's mention as theirs, other mentions by handle, **bold** as
    *bold*, and [text](url) as <url|text>."""

    def mention(match) -> str:
        actor = match.group(1)
        slack_user = re.search(r"slack:user:([A-Z0-9]+)$", actor)
        return f"<@{slack_user.group(1)}>" if slack_user else "@" + actors.get(actor, {}).get("handle", actor)

    text = re.sub(r"@\[([^\]\s]+)\]", mention, text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<\2|\1>", text)
    return re.sub(r"\*\*([^*\n]+)\*\*", r"*\1*", text)


def from_slack(text: str) -> str:
    """Slack mrkdwn as board markdown: user mentions as exact mentions, links as markdown, entities decoded."""
    text = re.sub(r"<@([A-Z0-9]+)(\|[^>]*)?>", lambda m: f"@[slack:user:{m.group(1)}]", text)
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    text = re.sub(r"<#[A-Z0-9]+\|([^>]+)>", r"#\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


class SlackSync:
    """A two-way mirror of Slack channels and board channels, run by the board itself.

    Each Slack message in a mirrored channel lands on the board as its Slack user, a profile of the sync's own
    principal; each board message posted in a mirrored channel lands in Slack under its author's name and avatar,
    in the same thread. Edits, deletes and reactions follow both ways. Messages the board posted are never
    imported back, and imported messages are never posted back.
    """

    def __init__(self, board: Board, sync: Sync, api: SlackApi, signing_secret: str, mirrors: Dict[str, str]):
        self.board = board
        self.sync = sync
        self.api = api
        self.secret = signing_secret.encode()
        self.mirrors = dict(mirrors)
        self.by_board = {}
        self.users: Dict[str, tuple] = {}
        self.bot_user = None
        self.bot_id = None
        self.principal = Caller("herdctrl:sync:slack", "deployment", "slack", "Slack sync", FULL)
        board.log.db.executescript(SCHEMA)
        self.wake = threading.Event()

    def start(self) -> None:
        """Resolve `#name` mirrors to channel IDs, learn the bot's own IDs, and begin delivering board messages."""
        whoami = self.api.call("auth.test")
        self.bot_user, self.bot_id = whoami.get("user_id"), whoami.get("bot_id")
        names = {}
        cursor = ""
        while True:
            page = self.api.get("conversations.list", types="public_channel,private_channel", limit=200, cursor=cursor,
                                exclude_archived="true")
            names.update({f"#{c['name']}": c["id"] for c in page.get("channels", [])})
            cursor = page.get("response_metadata", {}).get("next_cursor", "")
            if not cursor:
                break
        resolved = {}
        for slack_channel, board_channel in self.mirrors.items():
            channel_id = names.get(slack_channel, slack_channel)
            resolved[channel_id] = board_channel
            self.board.write(lambda: self.ensure_channel(board_channel))
        self.mirrors = resolved
        self.by_board = {v: k for k, v in resolved.items()}
        with self.board.log.lock:
            self.board.log.db.execute("INSERT OR IGNORE INTO slack_position VALUES (1, ?)", (self.board.log.head(),))
        threading.Thread(target=self.deliver_loop, name="slack-out", daemon=True).start()

    def ensure_channel(self, path: str) -> None:
        if not self.board.log.db.execute("SELECT 1 FROM channels WHERE path=?", (path,)).fetchone():
            idx, _ = self.board.log.append("channel.created", {"channel": path, "by": self.principal.author()})
            self.board.log.touch_channel(path, idx, False, False)

    # ---- inbound: Slack's Events API --------------------------------------------------------

    def verify(self, headers: dict, body: bytes) -> None:
        stamp = headers.get("x-slack-request-timestamp", "")
        if not stamp.isdigit() or abs(time.time() - int(stamp)) > SKEW_SECONDS:
            raise BoardError(401, "unauthorized", "Slack's request is too old or has no timestamp")
        expected = "v0=" + hmac.new(self.secret, b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get("x-slack-signature", "")):
            raise BoardError(401, "unauthorized", "Slack's signature doesn't match")

    def webhook(self, headers: dict, body: bytes) -> dict:
        """Answer one Events API request: the URL check, or an event to import, verified by Slack's signature."""
        self.verify(headers, body)
        payload = json.loads(body)
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge")}
        if payload.get("type") == "event_callback":
            try:
                self.inbound(payload.get("event") or {})
            except BoardError as error:
                print(f"slack event not imported: {error.code}: {error.message}", flush=True)
        return {"ok": True}

    def author(self, user_id: str) -> dict:
        cached = self.users.get(user_id)
        if cached and time.time() - cached[0] < USER_TTL:
            return cached[1]
        try:
            user = self.api.get("users.info", user=user_id)["user"]
            profile = user.get("profile", {})
            author = {"id": f"slack:user:{user_id}", "handle": user.get("name") or user_id,
                      "name": profile.get("real_name") or profile.get("display_name") or user.get("name") or user_id,
                      "avatar": profile.get("image_72"), "isBot": bool(user.get("is_bot"))}
        except (BoardError, urllib.error.URLError):
            author = {"id": f"slack:user:{user_id}", "handle": user_id, "name": user_id, "avatar": None, "isBot": False}
        self.users[user_id] = (time.time(), author)
        return author

    def mentioned(self, text: str) -> List[dict]:
        return [self.author(user) for user in dict.fromkeys(re.findall(r"<@([A-Z0-9]+)", text))]

    def ours(self, event: dict) -> bool:
        return bool(event.get("bot_id") and event.get("bot_id") == self.bot_id or event.get("user") == self.bot_user
                    or event.get("app_id") and event.get("bot_profile", {}).get("bot_id") == self.bot_id)

    def inbound(self, event: dict) -> None:
        kind = event.get("type")
        channel = event.get("channel") or (event.get("item") or {}).get("channel")
        board_channel = self.mirrors.get(channel)
        if board_channel is None:
            return
        if kind == "message":
            subtype = event.get("subtype")
            if subtype == "message_changed":
                changed = event.get("message") or {}
                if self.ours(changed) or not changed.get("user"):
                    return
                origin = {"thread": f"slack:{channel}:{changed.get('thread_ts') or changed['ts']}", "message": changed["ts"]}
                text = from_slack(changed.get("text") or "")
                self.sync.import_write(self.principal, {"op": "edit", "author": self.author(changed["user"]), "from": KEY,
                                                        "origin": origin, "text": text, "mentioned": self.mentioned(changed.get("text") or "")})
                return
            if subtype == "message_deleted":
                previous = event.get("previous_message") or {}
                if self.ours(previous) or not previous.get("user"):
                    return
                origin = {"thread": f"slack:{channel}:{previous.get('thread_ts') or previous['ts']}", "message": previous["ts"]}
                self.sync.import_write(self.principal, {"op": "delete", "author": self.author(previous["user"]), "from": KEY, "origin": origin})
                return
            if subtype not in (None, "thread_broadcast", "file_share") or self.ours(event) or not event.get("user"):
                return
            self.import_message(channel, board_channel, event)
        elif kind in ("reaction_added", "reaction_removed"):
            item = event.get("item") or {}
            if event.get("user") == self.bot_user or item.get("type") != "message":
                return
            row = self.board.log.db.execute("SELECT message FROM sync_external_messages WHERE ext=? AND thread LIKE ?",
                                            (item.get("ts"), f"slack:{channel}:%")).fetchone()
            if row is None:
                return
            self.sync.import_write(self.principal, {"op": "react", "author": self.author(event["user"]), "from": KEY,
                                                    "message": str(row[0]), "emoji": event.get("reaction"),
                                                    "remove": kind == "reaction_removed"})

    def import_message(self, channel: str, board_channel: str, event: dict) -> None:
        ts, thread_ts = event["ts"], event.get("thread_ts") or event["ts"]
        thread = f"slack:{channel}:{thread_ts}"
        text = from_slack(event.get("text") or "") or "(a file)"
        body = {"op": "post", "author": self.author(event["user"]), "from": KEY, "text": text,
                "mentioned": self.mentioned(event.get("text") or ""), "id": f"slack:{channel}:{ts}"}
        if thread_ts != ts:
            root = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?", (thread,)).fetchone()
            found = self.sync.thread_row(root[0]) if root else None
            if found is None:
                return
            body.update(re=str(found["root"]), origin={"channel": f"slack:{channel}", "thread": thread, "subthread": None,
                                                        "message": ts, "context": None})
        else:
            body.update(channel=board_channel, origin={"channel": f"slack:{channel}", "thread": thread, "subthread": None,
                                                       "message": ts, "context": None})
        self.sync.import_write(self.principal, body)

    # ---- outbound: board messages into Slack -----------------------------------------------------

    def deliver_loop(self) -> None:
        while True:
            try:
                delivered = self.deliver_once()
            except Exception as error:
                print(f"slack delivery failed: {type(error).__name__}: {error}", flush=True)
                delivered = 0
            if not delivered:
                with self.board.log.lock:
                    self.board.log.changed.wait(5.0)

    def deliver_once(self) -> int:
        position = self.board.log.db.execute("SELECT idx FROM slack_position WHERE id=1").fetchone()[0]
        rows = self.board.log.events(position, 100)
        actors = self.board.log.actors()
        for row in rows:
            self.deliver(row, actors)
            with self.board.log.lock:
                self.board.log.db.execute("UPDATE slack_position SET idx=? WHERE id=1", (row["idx"],))
        return len(rows)

    def deliver(self, row, actors: Dict[str, dict]) -> None:
        if not row["snapshot"]:
            return
        message = json.loads(row["snapshot"])
        channel = self.by_board.get(message["channel"])
        payload = json.loads(row["payload"])
        if channel is None or message.get("noSync") or payload.get("from") == KEY:
            return
        kind = row["type"]
        copy = self.copy_of(message["id"], channel)
        if kind == "message.posted":
            if copy is not None:
                return
            thread_ts = None
            if message["re"] is not None:
                root_copy = self.copy_of(message["re"], channel)
                if root_copy is None:
                    return
                thread_ts = root_copy["message"]
            author = actors.get(message["by"]["actor"], {})
            name = author.get("name") or message["by"]["actor"]
            if author.get("via"):
                name = f"{name} via {author['via']['name']}"
            text = to_slack(message["text"], actors) or "(no text)"
            for file in message.get("attachments") or []:
                text += f"\n📎 {file['name']} ({file['type']}, {file['size']} bytes)"
            sent = self.api.call("chat.postMessage", channel=channel, text=text, thread_ts=thread_ts, username=name[:80],
                                 icon_url=author.get("avatar"), unfurl_links=False)
            ts = sent["ts"]
            thread = f"slack:{channel}:{thread_ts or ts}"

            def record():
                fresh = self.board.log.message(message["id"])
                self.sync.copy(message["id"], f"slack:{channel}", {"thread": thread, "message": ts})
                if message["re"] is None:
                    self.sync.attach(fresh["thread"], fresh["id"], fresh["channel"], f"slack:{channel}", thread)
                self.board.apply("message.synced", {"id": fresh["id"], "thread": fresh["thread"], "target": f"slack:{channel}",
                                                    "external": {"thread": thread, "message": ts}}, fresh)

            self.board.write(record)
        elif kind == "message.edited" and copy is not None:
            self.api.call("chat.update", channel=channel, ts=copy["message"], text=to_slack(message["text"], actors))
        elif kind == "message.deleted" and copy is not None:
            self.api.call("chat.delete", channel=channel, ts=copy["message"])
        elif kind in ("reaction.added", "reaction.removed") and copy is not None:
            method = "reactions.add" if kind == "reaction.added" else "reactions.remove"
            try:
                self.api.call(method, channel=channel, timestamp=copy["message"], name=payload["emoji"])
            except BoardError as error:
                if "already_reacted" not in error.message and "no_reaction" not in error.message:
                    raise

    def copy_of(self, message_id: int, channel: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                        (message_id, f"slack:{channel}")).fetchone()
        if row is not None:
            return json.loads(row[0])
        row = self.board.log.db.execute("SELECT thread, ext FROM sync_external_messages WHERE message=? AND thread LIKE ?",
                                        (message_id, f"slack:{channel}:%")).fetchone()
        return {"thread": row[0], "message": row[1]} if row else None
