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
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .access import FULL
from .attachments import IMPORT_BYTES_MAX, Attachments
from .avatars import known_agent
from .board import Board, Caller
from .errors import BoardError
from .sync import Sync

KEY = "slack"
SKEW_SECONDS = 300
USER_TTL = 3600
LINKS_MAX = 20
PERMALINK = re.compile(
    r"https://[a-z0-9-]+(?:\.enterprise)?\.slack\.com/archives/([A-Z0-9]+)/p(\d{10})(\d{6})((?:\?|&amp;|&)[^\s|>]*)?"
)
THREAD_TS_PARAM = re.compile(r"[?&]thread_ts=(\d+\.\d+)")
TARGET_RE = re.compile(r"^([A-Z0-9]+)(?::(\d+\.\d+))?$")
REFUSED_FILES = {
    "missing_scope", "not_allowed_token_type", "no_permission", "restricted_action",
    "file_uploads_disabled", "file_uploads_except_images_disabled", "file_upload_size_restricted",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS slack_position (id INTEGER PRIMARY KEY CHECK (id = 1), idx INTEGER NOT NULL);
"""


class SlackApi:
    """The Slack Web API calls used by the sync, authenticated with the bot token."""

    def __init__(self, token: str, base: str = "https://slack.com/api/"):
        self.token = token
        self.base = base.rstrip("/") + "/"

    def call(self, method: str, **params) -> dict:
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        request = urllib.request.Request(self.base + method, data=data, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.loads(response.read())
        if not answer.get("ok"):
            code = answer.get("error", "failed")
            needed = answer.get("needed")
            detail = f"{code} (needs {needed})" if needed else code
            raise BoardError(502, "slack_error", f"Slack {method}: {detail}")
        return answer

    def get(self, method: str, **params) -> dict:
        query = {k: v for k, v in params.items() if v is not None and v != ""}
        url = self.base + method + ("?" + urllib.parse.urlencode(query) if query else "")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.loads(response.read())
        if not answer.get("ok"):
            code = answer.get("error", "failed")
            needed = answer.get("needed")
            detail = f"{code} (needs {needed})" if needed else code
            raise BoardError(502, "slack_error", f"Slack {method}: {detail}")
        return answer

    def download(self, url: str, limit: int = IMPORT_BYTES_MAX) -> bytes:
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise BoardError(413, "attachment_too_large", "Slack file exceeds the 25 MB import limit")
        return data

    def put_external(self, upload_url: str, data: bytes, content_type: str) -> None:
        request = urllib.request.Request(upload_url, data=data, method="POST",
                                         headers={"Content-Type": content_type or "application/octet-stream"})
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()


def slack_code(error: BoardError) -> str:
    msg = error.message
    if ": " in msg:
        msg = msg.split(": ", 1)[1]
    return msg.split(" ", 1)[0].split(",", 1)[0]


def ts_iso(ts: Optional[str]) -> Optional[str]:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except ValueError:
        return None


def parse_permalink(url: str) -> Optional[dict]:
    found = PERMALINK.match(url.strip())
    if not found:
        return None
    channel, seconds, micros, query = found.groups()
    ts = f"{seconds}.{micros}"
    clean_query = (query or "").replace("&amp;", "&")
    thread_match = THREAD_TS_PARAM.search(clean_query)
    return {"url": found.group(0).replace("&amp;", "&"), "channel": channel, "ts": ts,
            "thread": thread_match.group(1) if thread_match else ts}


def to_slack(text: str, actors: Dict[str, dict]) -> str:
    """Board markdown as Slack mrkdwn: Slack user mentions, other handles, bold, and links."""
    def mention(match) -> str:
        actor = match.group(1)
        slack_user = re.search(r"slack:user:([A-Z0-9]+)$", actor)
        return f"<@{slack_user.group(1)}>" if slack_user else "@" + actors.get(actor, {}).get("handle", actor)

    text = re.sub(r"@\[([^\]\s]+)\]", mention, text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<\2|\1>", text)
    return re.sub(r"\*\*([^*\n]+)\*\*", r"*\1*", text)


def from_slack(text: str) -> str:
    """Slack mrkdwn as board markdown: mentions, links, channel links, and HTML entities."""
    text = re.sub(r"<@([A-Z0-9]+)(\|[^>]*)?>", lambda m: f"@[slack:user:{m.group(1)}]", text)
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    text = re.sub(r"<#[A-Z0-9]+\|([^>]+)>", r"#\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def files_summary(files: Optional[List[dict]]) -> List[dict]:
    return [{"name": (f.get("name") or f.get("title") or "file")[:1000],
             "url": (f.get("permalink") or "")[:4000] or None}
            for f in (files or [])[:20]]


def snapshot_of(att: dict, ts: str) -> dict:
    return {"author": (att.get("author_subname") or att.get("author_name") or att.get("author_id") or "someone")[:256],
            "text": from_slack(att.get("text") or "")[:10_000],
            "createdAt": ts_iso(att.get("ts") or ts),
            "files": files_summary(att.get("files"))}


def slack_links(text: str, attachments: Optional[List[dict]] = None) -> List[dict]:
    """Extract every Slack permalink in text or forwarded `is_share` attachments, paired with its unfurl snapshot."""
    atts = attachments or []
    links: List[dict] = []

    def add(found: dict, att: Optional[dict]) -> None:
        thread_key = f"{KEY}:{found['channel']}:{found['thread']}"
        for existing in links:
            if existing["url"] == found["url"] or (existing["thread"] == thread_key and existing["externalMessage"] == found["ts"]):
                if existing["snapshot"] is None and att is not None:
                    existing["snapshot"] = snapshot_of(att, found["ts"])
                return
        if len(found["url"]) > 4000 or len(links) >= LINKS_MAX:
            return
        links.append({"url": found["url"], "thread": thread_key, "externalMessage": found["ts"], "message": None,
                      "snapshot": snapshot_of(att, found["ts"]) if att else None})

    for match in PERMALINK.finditer(text or ""):
        found = parse_permalink(match.group(0))
        if not found:
            continue
        unfurl = next((a for a in atts if a.get("is_msg_unfurl") and (
            (a.get("channel_id") == found["channel"] and a.get("ts") == found["ts"])
            or (a.get("from_url") or "").replace("&amp;", "&") == found["url"])), None)
        add(found, unfurl)
    for att in atts:
        if att.get("is_share"):
            found = parse_permalink(att.get("from_url") or att.get("original_url") or "")
            if found:
                add(found, att)
    return links


def forward_text(links: List[dict]) -> str:
    """Format forwarded messages with no text of their own as quoted markdown plus permalink."""
    parts = []
    for link in links:
        snap = link.get("snapshot")
        if not snap:
            continue
        author = snap["author"]
        lines = snap["text"].strip().split("\n") if snap["text"].strip() else [""]
        quoted = [f"> **{author}**: {lines[0]}"] + [f"> {line}" for line in lines[1:]]
        parts.append("\n".join(line.rstrip() for line in quoted) + f"\n\n{link['url']}")
    return "\n\n".join(parts)


REPO_TAG = re.compile(r"^\s*(?:`([^`\n]+)`|\[([^\]\n]+)\]|([a-z0-9][a-z0-9._/-]*):)\s*", re.IGNORECASE)


def board_label(board_channel: str) -> str:
    """Short repo tag shown at the start of root messages in a shared Slack channel."""
    parts = board_channel.split("/")
    return parts[-1] if parts else board_channel


class SlackSync:
    """Two-way mirror of Slack channels and board channels, including files, typing, permalinks, unfurls, read & join."""

    def __init__(self, board: Board, sync: Sync, files: Attachments, api: SlackApi, signing_secret: str,
                 mirrors: Dict[str, Any], allow_join: bool = True, auto_prefix: Optional[str] = None,
                 invite_users: Optional[List[str]] = None):
        self.board = board
        self.sync = sync
        self.files = files
        self.api = api
        self.secret = signing_secret.encode()
        self.raw_mirrors = dict(mirrors)
        self.mirrors: Dict[str, List[str]] = {}
        self.by_board: Dict[str, str] = {}
        self.allow_join = allow_join
        self.auto_prefix = (auto_prefix or "").strip().lower() or None
        self.invite_users = [u.strip() for u in (invite_users or []) if u.strip()]
        self.mirror_lock = threading.Lock()
        self.users: Dict[str, Tuple[float, dict]] = {}
        self.permalinks: Dict[Tuple[str, str], Optional[str]] = {}
        self.channels_cache: Dict[str, str] = {}
        self.bot_user: Optional[str] = None
        self.bot_id: Optional[str] = None
        self.team_id: Optional[str] = None
        self.principal = Caller("herdctrl:sync:slack", "deployment", "slack", "Slack sync", FULL)
        board.log.db.executescript(SCHEMA)
        sync.register_provider(KEY, self)

    def start(self) -> None:
        """Resolve `#name` mirrors (1-to-1 or many-to-1), auto-mirror if enabled, and start outbound delivery."""
        whoami = self.api.call("auth.test")
        self.bot_user = whoami.get("user_id")
        self.bot_id = whoami.get("bot_id")
        self.team_id = whoami.get("team_id")
        self.refresh_channels()
        resolved: Dict[str, List[str]] = {}
        by_board: Dict[str, str] = {}
        for slack_channel, target in self.raw_mirrors.items():
            channel_id = self.channels_cache.get(slack_channel, slack_channel)
            board_channels = list(target) if isinstance(target, list) else [target]
            resolved[channel_id] = board_channels
            for bc in board_channels:
                by_board[bc] = channel_id
                self.board.write(lambda path=bc: self.ensure_channel(path))
        self.mirrors = resolved
        self.by_board = by_board
        if self.auto_prefix:
            rows = self.board.log.db.execute("SELECT path FROM channels WHERE path LIKE 'repo/%' ORDER BY path").fetchall()
            for (path,) in rows:
                try:
                    self.ensure_mirror(path)
                except Exception as error:
                    print(f"slack auto-mirror for {path} failed: {error}", flush=True)
        with self.board.log.lock:
            self.board.log.db.execute("INSERT OR IGNORE INTO slack_position VALUES (1, ?)", (self.board.log.head(),))
        threading.Thread(target=self.deliver_loop, name="slack-out", daemon=True).start()

    def auto_slack_name(self, board_channel: str) -> Optional[str]:
        """`repo/jcllobet/pastor-ai` with prefix `agent-` -> `agent-pastor-ai` (Slack-safe, <=80 chars)."""
        if not self.auto_prefix or not board_channel.startswith("repo/"):
            return None
        parts = board_channel.split("/")
        if len(parts) < 3:
            return None
        slug = re.sub(r"[^a-z0-9_-]+", "-", parts[2].lower()).strip("-_") or "repo"
        return f"{self.auto_prefix}{slug}"[:80].rstrip("-_")

    def ensure_mirror(self, board_channel: str) -> Optional[str]:
        """Ensure a `repo/<owner>/<name>` board channel has a mirrored `#<auto_prefix><name>` Slack channel."""
        if board_channel in self.by_board:
            return self.by_board[board_channel]
        name = self.auto_slack_name(board_channel)
        if not name:
            return None
        with self.mirror_lock:
            if board_channel in self.by_board:
                return self.by_board[board_channel]
            cid = self.channels_cache.get("#" + name)
            if cid is None:
                self.refresh_channels()
                cid = self.channels_cache.get("#" + name)
            if cid is None:
                try:
                    created = self.api.call("conversations.create", name=name, is_private=False)
                    cid = (created.get("channel") or {}).get("id")
                    if cid:
                        self.channels_cache["#" + name] = cid
                except BoardError as error:
                    if slack_code(error) == "name_taken":
                        self.refresh_channels()
                        cid = self.channels_cache.get("#" + name)
                    else:
                        raise
            if not cid:
                return None
            try:
                self.api.call("conversations.join", channel=cid)
            except BoardError:
                pass
            for uid in self.invite_users:
                try:
                    self.api.call("conversations.invite", channel=cid, users=uid)
                except BoardError:
                    pass
            self.mirrors.setdefault(cid, []).append(board_channel)
            self.by_board[board_channel] = cid
            print(f"slack auto-mirrored #{name} ({cid}) <-> {board_channel}", flush=True)
            return cid

    def refresh_channels(self) -> Dict[str, str]:
        names: Dict[str, str] = {}
        cursor = ""
        while True:
            page = self.api.get("conversations.list", types="public_channel,private_channel", limit=200,
                                cursor=cursor, exclude_archived="true")
            names.update({f"#{c['name']}": c["id"] for c in page.get("channels", []) if c.get("name") and c.get("id")})
            cursor = page.get("response_metadata", {}).get("next_cursor", "")
            if not cursor:
                break
        self.channels_cache = names
        return names

    def ensure_channel(self, path: str) -> None:
        if not self.board.log.db.execute("SELECT 1 FROM channels WHERE path=?", (path,)).fetchone():
            idx, _ = self.board.log.append("channel.created", {"channel": path, "by": self.principal.author()})
            self.board.log.touch_channel(path, idx, False, False)

    def resolve_channel(self, name_or_id: str) -> str:
        if not name_or_id.startswith("#"):
            return name_or_id
        if name_or_id in self.channels_cache:
            return self.channels_cache[name_or_id]
        self.refresh_channels()
        if name_or_id not in self.channels_cache:
            raise BoardError(404, "channel_not_found", f"no Slack channel named {name_or_id}")
        return self.channels_cache[name_or_id]

    def resolve_target(self, rest: str, kind: str) -> Tuple[str, str]:
        parsed = self.parse_target(rest)
        if parsed["thread"]:
            return f"{parsed['channel']}:{parsed['thread']}", "thread"
        return parsed["channel"], "channel"

    def parse_target(self, target: str) -> dict:
        link = parse_permalink(target)
        if link:
            return {"channel": link["channel"], "thread": link["thread"]}
        if target.startswith("#"):
            return {"channel": self.resolve_channel(target), "thread": None}
        match = TARGET_RE.match(target)
        if not match:
            raise BoardError(400, "invalid_target",
                             f"not a Slack channel, thread, or message link: {target} (try #name, C0123, C0123:ts, or a permalink)")
        return {"channel": match.group(1), "thread": match.group(2)}

    # ---- provider hooks (links, url, typing, read, join) ------------------------------------

    def locate(self, url: str) -> Optional[dict]:
        found = parse_permalink(url)
        return {"thread": f"{found['channel']}:{found['thread']}", "message": found["ts"]} if found else None

    def url(self, ext_thread: str, message_ts: str) -> Optional[str]:
        parts = ext_thread.split(":")
        channel = parts[1] if len(parts) >= 2 and parts[0] == KEY else parts[0]
        if not channel or not message_ts:
            return None
        cache_key = (channel, message_ts)
        if cache_key in self.permalinks:
            return self.permalinks[cache_key]
        try:
            link = self.api.get("chat.getPermalink", channel=channel, message_ts=message_ts).get("permalink")
        except (BoardError, urllib.error.URLError):
            link = None
        self.permalinks[cache_key] = link
        return link

    def typing(self, ext_thread: str, status: Optional[str]) -> bool:
        parts = ext_thread.split(":")
        if len(parts) < 3 or parts[0] != KEY:
            return False
        channel, thread_ts = parts[1], parts[2]
        self.api.call("assistant.threads.setStatus", channel_id=channel, thread_ts=thread_ts,
                      status=status or "is typing...")
        return True

    def read(self, target: str, limit: int = 50, after: Optional[str] = None) -> dict:
        """Read a public Slack channel or thread on demand without storing it on the board."""
        parsed = self.parse_target(target)
        channel, thread = parsed["channel"], parsed["thread"]
        info = self.channel_info(channel)
        name = info.get("name")
        label = f"#{name}" if name else channel
        if info.get("is_private") or info.get("is_im") or info.get("is_mpim"):
            raise BoardError(403, "private_channel", f"{label} is private: the board only reads public channels on demand")
        if info.get("is_ext_shared"):
            raise BoardError(403, "shared_channel", f"{label} is shared with another organization")
        if not info.get("is_member"):
            raise BoardError(403, "not_in_channel", f"the Slack app isn't in {label}")
        if thread:
            page = self.api.get("conversations.replies", channel=channel, ts=thread, limit=limit, cursor=after or "")
            raw_msgs = page.get("messages") or []
        else:
            page = self.api.get("conversations.history", channel=channel, limit=limit, cursor=after or "")
            raw_msgs = list(reversed(page.get("messages") or []))
        next_cursor = (page.get("response_metadata") or {}).get("next_cursor") or None
        messages = []
        for m in raw_msgs[:limit]:
            if not m.get("ts"):
                continue
            author = self.author(m["user"])["name"] if m.get("user") else (m.get("username") or (m.get("bot_profile") or {}).get("name") or "someone")
            messages.append({"id": m["ts"], "thread": f"{channel}:{m.get('thread_ts') or m['ts']}",
                             "author": author[:256], "text": from_slack(m.get("text") or "")[:10_000],
                             "createdAt": ts_iso(m["ts"]), "replies": m.get("reply_count", 0),
                             "files": files_summary(m.get("files"))})
        return {"channel": channel, "name": name, "thread": thread, "messages": messages,
                "more": bool(page.get("has_more") or next_cursor), "next": next_cursor}

    def join(self, target: str) -> dict:
        """Add the Slack app to a public, non-shared channel so it can be read on demand."""
        if not self.allow_join:
            raise BoardError(403, "join_disabled", "this board doesn't join Slack channels")
        channel = self.parse_target(target)["channel"]
        info = self.channel_info(channel)
        name = info.get("name")
        label = f"#{name}" if name else channel
        if info.get("is_private") or info.get("is_im") or info.get("is_mpim"):
            raise BoardError(403, "private_channel", f"{label} is private: the app can only be invited there")
        if info.get("is_ext_shared"):
            raise BoardError(403, "shared_channel", f"{label} is shared with another organization")
        if info.get("is_member"):
            return {"channel": channel, "name": name, "joined": False}
        self.api.call("conversations.join", channel=channel)
        return {"channel": channel, "name": name, "joined": True}

    def channel_info(self, channel: str) -> dict:
        try:
            info = self.api.get("conversations.info", channel=channel).get("channel")
        except BoardError as error:
            if slack_code(error) == "channel_not_found":
                raise BoardError(404, "channel_not_found", f"no Slack channel {channel}") from None
            raise
        if not info:
            raise BoardError(404, "channel_not_found", f"no Slack channel {channel}")
        return info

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
                      "avatar": profile.get("image_72"), "isBot": bool(user.get("is_bot")),
                      "restricted": bool(user.get("is_restricted") or user.get("is_ultra_restricted") or user.get("is_stranger")),
                      "team_id": user.get("team_id")}
        except (BoardError, urllib.error.URLError):
            author = {"id": f"slack:user:{user_id}", "handle": user_id, "name": user_id, "avatar": None, "isBot": False}
        self.users[user_id] = (time.time(), author)
        return author

    def mentioned(self, text: str) -> List[dict]:
        return [self.author(user) for user in dict.fromkeys(re.findall(r"<@([A-Z0-9]+)", text))]

    def ours(self, event: dict) -> bool:
        return bool(event.get("bot_id") and event.get("bot_id") == self.bot_id or event.get("user") == self.bot_user
                    or event.get("app_id") and event.get("bot_profile", {}).get("bot_id") == self.bot_id)

    def fetch_missing_links(self, links: List[dict], poster: dict) -> List[dict]:
        """Fill snapshots for Slack permalinks that Slack didn't unfurl, only from public non-shared channels the bot is in."""
        may_read = poster.get("isBot") or (not poster.get("restricted") and (not self.team_id or poster.get("team_id") in (None, self.team_id)))
        for link in links:
            if link.get("snapshot") is not None or not may_read:
                continue
            parts = link["thread"].split(":")
            if len(parts) < 3 or parts[0] != KEY:
                continue
            channel, thread_ts, msg_ts = parts[1], parts[2], link["externalMessage"]
            try:
                info = self.channel_info(channel)
                if info.get("is_private") or info.get("is_im") or info.get("is_mpim") or info.get("is_ext_shared") or not info.get("is_member"):
                    continue
                page = self.api.get("conversations.replies", channel=channel, ts=thread_ts,
                                    oldest=msg_ts, latest=msg_ts, inclusive="true", limit=1)
                found = next((m for m in page.get("messages") or [] if m.get("ts") == msg_ts), None)
                if found:
                    who = self.author(found["user"])["name"] if found.get("user") else (found.get("username") or "someone")
                    link["snapshot"] = {"author": who[:256], "text": from_slack(found.get("text") or "")[:10_000],
                                        "createdAt": ts_iso(found.get("ts")), "files": files_summary(found.get("files"))}
            except (BoardError, urllib.error.URLError):
                continue
        return links

    def import_files(self, raw_files: Optional[List[dict]], author: dict) -> List[str]:
        ids = []
        actor = f"{self.principal.principal}+{author['id']}"
        for item in (raw_files or [])[:10]:
            url = item.get("url_private_download") or item.get("url_private")
            if not url:
                continue
            try:
                data = self.api.download(url, IMPORT_BYTES_MAX)
                stored = self.files.import_bytes(item.get("name") or item.get("title"), item.get("mimetype"), data, actor)
                ids.append(stored["id"])
            except (BoardError, urllib.error.URLError) as error:
                print(f"slack file import skipped ({item.get('name')}): {error}", flush=True)
        return ids

    def inbound(self, event: dict) -> None:
        kind = event.get("type")
        channel = event.get("channel") or (event.get("item") or {}).get("channel")
        board_channels = self.mirrors.get(channel)
        if not board_channels:
            return
        if kind == "message":
            subtype = event.get("subtype")
            if subtype == "message_changed":
                changed = event.get("message") or {}
                previous = event.get("previous_message") or {}
                if not changed.get("ts"):
                    return
                origin = {"thread": f"slack:{channel}:{changed.get('thread_ts') or changed['ts']}", "message": changed["ts"]}
                atts = changed.get("attachments") or []
                if any(a.get("is_msg_unfurl") for a in atts) and changed.get("text") == previous.get("text"):
                    links = slack_links(changed.get("text") or "", atts)
                    if links:
                        who = self.author(changed["user"]) if changed.get("user") else {"id": f"slack:bot:{self.bot_id or 'slack'}", "handle": "slack", "name": "Slack", "avatar": None, "isBot": True}
                        self.sync.import_write(self.principal, {"op": "links", "author": who, "from": KEY, "origin": origin, "links": links})
                    return
                if self.ours(changed) or not changed.get("user"):
                    return
                who = self.author(changed["user"])
                text = from_slack(changed.get("text") or "")
                self.sync.import_write(self.principal, {"op": "edit", "author": who, "from": KEY,
                                                        "origin": origin, "text": text, "mentioned": self.mentioned(changed.get("text") or "")})
                links = self.fetch_missing_links(slack_links(changed.get("text") or "", atts), who)
                if links:
                    self.sync.import_write(self.principal, {"op": "links", "author": who, "from": KEY, "origin": origin, "links": links})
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
            self.import_message(channel, board_channels, event)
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

    def route_shared(self, board_channels: List[str], text: str) -> Tuple[str, str]:
        """In a shared Slack channel, route a top-level message prefixed with `` `repo` `` to that repo's board channel."""
        if len(board_channels) == 1:
            return board_channels[0], text
        found = REPO_TAG.match(text)
        if found:
            wanted = (found.group(1) or found.group(2) or found.group(3) or "").strip().lower()
            for bc in board_channels:
                if wanted in (bc.lower(), board_label(bc).lower()):
                    rest = text[found.end():].strip()
                    return bc, rest or text
        return board_channels[0], text

    def import_message(self, channel: str, board_channels: List[str], event: dict) -> None:
        ts, thread_ts = event["ts"], event.get("thread_ts") or event["ts"]
        thread = f"slack:{channel}:{thread_ts}"
        who = self.author(event["user"])
        raw_text = event.get("text") or ""
        links = self.fetch_missing_links(slack_links(raw_text, event.get("attachments")), who)
        attachment_ids = self.import_files(event.get("files"), who)
        text = from_slack(raw_text)
        if not text.strip() and links:
            text = forward_text(links)
        if not text.strip() and not attachment_ids:
            text = "(a file)"
        body: Dict[str, Any] = {"op": "post", "author": who, "from": KEY, "text": text,
                                "mentioned": self.mentioned(raw_text), "id": f"slack:{channel}:{ts}"}
        if attachment_ids:
            body["attachments"] = attachment_ids
        if links:
            body["links"] = links
        if thread_ts != ts:
            root = self.board.log.db.execute("SELECT thread FROM sync_external_threads WHERE target=?", (thread,)).fetchone()
            found = self.sync.thread_row(root[0]) if root else None
            if found is None:
                return
            body.update(re=str(found["root"]), origin={"channel": f"slack:{channel}", "thread": thread, "subthread": None,
                                                        "message": ts, "context": None})
        else:
            chosen, cleaned = self.route_shared(board_channels, text)
            body["text"] = cleaned
            body.update(channel=chosen, origin={"channel": f"slack:{channel}", "thread": thread, "subthread": None,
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

    def slack_targets_for(self, message: dict) -> List[Tuple[str, Optional[str]]]:
        """All Slack (channel_id, forced_thread_ts) destinations for `message`: configured mirror plus thread targets."""
        out: List[Tuple[str, Optional[str]]] = []
        seen = set()
        mirrored = self.by_board.get(message["channel"])
        if mirrored:
            out.append((mirrored, None))
            seen.add(mirrored)
        thread_row = self.sync.thread_row(message["thread"])
        for target in (thread_row["targets"] if thread_row else []):
            if not target.startswith(KEY + ":"):
                continue
            parts = target.split(":")
            channel = parts[1]
            thread_ts = parts[2] if len(parts) >= 3 else None
            if channel not in seen:
                out.append((channel, thread_ts))
                seen.add(channel)
        return out

    def upload_files(self, channel: str, thread_ts: str, attachments: List[dict]) -> Optional[List[str]]:
        uploaded: List[dict] = []
        for file in attachments:
            data = self.files.read_bytes(file["id"])
            if data is None:
                continue
            ticket = self.api.get("files.getUploadURLExternal", filename=file["name"], length=len(data))
            self.api.put_external(ticket["upload_url"], data, file["type"])
            uploaded.append({"id": ticket["file_id"], "title": file["name"]})
        if not uploaded:
            return []
        self.api.call("files.completeUploadExternal", files=uploaded, channel_id=channel, thread_ts=thread_ts)
        return [item["id"] for item in uploaded]

    def deliver(self, row, actors: Dict[str, dict]) -> None:
        payload = json.loads(row["payload"])
        if row["type"] == "channel.created":
            channel = payload.get("channel")
            if channel and self.auto_prefix:
                self.ensure_mirror(channel)
            return
        if not row["snapshot"]:
            return
        message = json.loads(row["snapshot"])
        if message.get("noSync") or payload.get("from") == KEY:
            return
        if self.auto_prefix and message["channel"] not in self.by_board:
            self.ensure_mirror(message["channel"])
        targets = self.slack_targets_for(message)
        if not targets:
            return
        kind = row["type"]
        for channel, forced_thread in targets:
            self.deliver_to(kind, message, payload, actors, channel, forced_thread)

    def icon_for(self, message: dict, author: dict) -> Optional[str]:
        """Pick a raster `icon_url` for Slack: explicit avatar, built-in agent PNG, or GitHub user avatar."""
        avatar = author.get("avatar")
        if isinstance(avatar, str) and avatar.startswith("https://"):
            if "/avatars/" in avatar and not avatar.endswith(".png"):
                return avatar.removesuffix(".svg") + ".png"
            if not avatar.endswith(".svg"):
                return avatar
        agent_key = known_agent((message.get("by") or {}).get("profile"))
        if agent_key:
            return f"{self.board.url.rstrip('/')}/avatars/{agent_key}.png"
        if author.get("kind") == "person" and author.get("handle"):
            handle = re.sub(r"[^A-Za-z0-9-]", "", str(author["handle"]))
            if handle:
                return f"https://github.com/{handle}.png?size=128"
        return None

    def deliver_to(self, kind: str, message: dict, payload: dict, actors: Dict[str, dict],
                   channel: str, forced_thread: Optional[str]) -> None:
        copy = self.copy_of(message["id"], channel)
        if kind == "message.posted":
            if copy is not None:
                return
            thread_ts = forced_thread
            if message["re"] is not None:
                root_copy = self.copy_of(message["re"], channel)
                if root_copy is None:
                    return
                thread_ts = root_copy["message"]
            author = actors.get(message["by"]["actor"], {})
            name = author.get("name") or message["by"]["actor"]
            if author.get("via"):
                name = f"{name} via {author['via']['name']}"
            text = to_slack(message["text"], actors) or "(a file)"
            if message["re"] is None and len(self.mirrors.get(channel, [])) > 1:
                tag = f"`{board_label(message['channel'])}`"
                if not text.startswith(tag):
                    text = f"{tag} {text}"
            try:
                sent = self.api.call("chat.postMessage", channel=channel, text=text, thread_ts=thread_ts,
                                     username=name[:80], icon_url=self.icon_for(message, author), unfurl_links=False)
            except BoardError as error:
                self.record_failure(message["id"], f"slack:{channel}", error.message)
                return
            ts = sent["ts"]
            root_ts = thread_ts or ts
            thread = f"slack:{channel}:{root_ts}"
            file_ids: Optional[List[str]] = None
            if message.get("attachments"):
                try:
                    file_ids = self.upload_files(channel, root_ts, message["attachments"])
                except BoardError as error:
                    if slack_code(error) in REFUSED_FILES:
                        file_ids = None
                        lines = "\n".join(f"📎 {f['name']} ({f['type']}, {f['size']} bytes)" for f in message["attachments"])
                        try:
                            self.api.call("chat.update", channel=channel, ts=ts, text=f"{text}\n{lines}")
                        except BoardError:
                            pass
                    else:
                        print(f"slack file upload failed for #{message['id']}: {error.message}", flush=True)

            def record():
                fresh = self.board.log.message(message["id"])
                copy_doc: Dict[str, Any] = {"thread": thread, "message": ts}
                if file_ids is not None:
                    copy_doc["files"] = file_ids
                self.sync.copy(message["id"], f"slack:{channel}", copy_doc)
                if message["re"] is None:
                    self.sync.attach(fresh["thread"], fresh["id"], fresh["channel"], f"slack:{channel}", thread)
                self.board.apply("message.synced", {"id": fresh["id"], "thread": fresh["thread"],
                                                    "target": f"slack:{channel}", "external": {"thread": thread, "message": ts}}, fresh)
                if message.get("attachments"):
                    self.board.apply("message.files_synced", {"id": fresh["id"], "thread": fresh["thread"],
                                                              "target": f"slack:{channel}", "files": file_ids}, fresh)

            self.board.write(record)
        elif kind == "message.edited" and copy is not None:
            self.api.call("chat.update", channel=channel, ts=copy["message"], text=to_slack(message["text"], actors))
        elif kind == "message.deleted" and copy is not None:
            self.api.call("chat.delete", channel=channel, ts=copy["message"])
            for fid in copy.get("files") or []:
                try:
                    self.api.call("files.delete", file=fid)
                except BoardError:
                    pass
        elif kind in ("reaction.added", "reaction.removed") and copy is not None:
            method = "reactions.add" if kind == "reaction.added" else "reactions.remove"
            try:
                self.api.call(method, channel=channel, timestamp=copy["message"], name=payload["emoji"])
            except BoardError as error:
                if "already_reacted" not in error.message and "no_reaction" not in error.message:
                    raise

    def record_failure(self, message_id: int, target: str, reason: str) -> None:
        def run():
            fresh = self.board.log.message(message_id)
            if fresh is None:
                return
            before = json.loads(json.dumps(fresh))
            fresh["undelivered"][target] = reason[:500]
            self.board.apply("message.sync_failed", {"id": fresh["id"], "thread": fresh["thread"],
                                                     "target": target, "error": reason[:500]}, fresh, before)
        self.board.write(run)

    def copy_of(self, message_id: int, channel: str) -> Optional[dict]:
        row = self.board.log.db.execute("SELECT copy FROM sync_copies WHERE message=? AND target=?",
                                        (message_id, f"slack:{channel}")).fetchone()
        if row is not None:
            return json.loads(row[0])
        row = self.board.log.db.execute("SELECT thread, ext FROM sync_external_messages WHERE message=? AND thread LIKE ?",
                                        (message_id, f"slack:{channel}:%")).fetchone()
        return {"thread": row[0], "message": row[1]} if row else None
