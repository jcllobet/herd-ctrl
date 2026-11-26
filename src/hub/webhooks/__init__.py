import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import socket
import ssl
from typing import List, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

from contract import parse
from hub import delivery, network, registry
from hub.db import transaction
from hub.events import append
from contract.platform import PastorError, log_event, now_ms

REPLAY_WINDOW_MS = 5 * 60 * 1000
DEBOUNCE_MS = 10 * 1000
BACKOFF_MS = (2_000, 10_000)
FAILURES_TO_OFFLINE = len(BACKOFF_MS) + 1
TIMEOUT_S = 5.0
MAX_ANSWER = 64 * 1024
SENT, FAILED = "sent", "failed"

INSTRUCTIONS = ("Call pastor_inbox on the Pastor MCP server, then answer with pastor_send or pastor_decide. "
                "Call pastor_inbox again before you stop: an empty inbox ends your run.")
NUDGE_INSTRUCTIONS = "A reply you owe is past its deadline. " + INSTRUCTIONS
PING_INSTRUCTIONS = "Pastor is checking this webhook: there is nothing to read. Answer 2xx and do nothing else."


def sign(secret: str, timestamp_ms: int, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), b"%d." % timestamp_ms + body, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, signature: str, body: bytes, now: Optional[int] = None) -> None:
    if not timestamp.isdigit():
        raise PastorError("unauthorized", "X-Pastor-Timestamp is not a time in milliseconds",
                          "Send the timestamp the signature was made with.")
    stamp = int(timestamp)
    if not hmac.compare_digest(sign(secret, stamp, body).encode(), signature.encode()):
        raise PastorError("unauthorized", "the signature does not match the body",
                          "Sign \"<ms>.<body>\" with the webhook's secret.")
    if abs((now_ms() if now is None else now) - stamp) > REPLAY_WINDOW_MS:
        raise PastorError("unauthorized", "the wake was signed more than 5 minutes from now",
                          "A replayed wake is refused; the hub sends a fresh one.")


class Target(NamedTuple):
    https: bool
    host: str
    port: int
    path: str
    address: str


def _reachable(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback or ip.is_global:
        return True
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return os.environ.get("PASTOR_WEBHOOK_PRIVATE") == "allow"


def target(url: str) -> Target:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or any(ord(c) <= 32 for c in url):
        raise PastorError("invalid_input", "$.url: must be an http or https URL with a host",
                          "Use the URL of the hosted agent's webhook, such as https://example.com/pastor.")
    if parts.username is not None or parts.password is not None:
        raise PastorError("invalid_input", "$.url: credentials in the URL are never sent",
                          "The signature authenticates the hub; put any token of your own in the path or query.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (ValueError, OSError) as exc:
        raise PastorError("invalid_input", f"$.url: {parts.hostname} cannot be reached: {exc}",
                          "Check the host name and port.") from None
    addresses = [info[4][0] for info in found]
    refused = [address for address in addresses if not _reachable(address)]
    if refused:
        raise PastorError("forbidden", f"$.url: {parts.hostname} resolves to {refused[0]}, which wakes never reach",
                          "Use a public address, or this machine for a local stand-in. A private network needs "
                          "PASTOR_WEBHOOK_PRIVATE=allow on the hub; link-local addresses are always refused.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(parts.scheme == "https", parts.hostname, port, path, addresses[0])


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, to: Target):
        super().__init__(to.host, to.port, timeout=TIMEOUT_S)
        self.address = to.address

    def connect(self) -> None:
        self.sock = socket.create_connection((self.address, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, to: Target):
        super().__init__(to.host, to.port, timeout=TIMEOUT_S, context=ssl.create_default_context())
        self.address = to.address

    def connect(self) -> None:
        sock = socket.create_connection((self.address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _wake(agent: str, threads: List[str], messages: List[str], reply_by_ms: Optional[int], instructions: str) -> dict:
    return {"event": "pastor.wake", "agent": agent, "threads": threads, "messages": messages,
            "reply_by_ms": reply_by_ms, "instructions": instructions}


def _post(url: str, secret: str, wake: dict) -> Optional[str]:
    body = json.dumps(parse("wake@1", wake), separators=(",", ":")).encode()
    stamp = now_ms()
    try:
        to = target(url)
        connection = (_PinnedHTTPS if to.https else _PinnedHTTP)(to)
        try:
            connection.request("POST", to.path, body, {
                "Content-Type": "application/json", "User-Agent": "pastor-hub",
                "X-Pastor-Timestamp": str(stamp), "X-Pastor-Signature": sign(secret, stamp, body)})
            answer = connection.getresponse()
            answer.read(MAX_ANSWER)
        finally:
            connection.close()
    except PastorError as exc:
        return exc.message
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"[:200]
    except http.client.HTTPException as exc:
        return f"the webhook's answer is not HTTP ({type(exc).__name__})"
    return None if 200 <= answer.status < 300 else f"the webhook answered {answer.status}"


class Pending(NamedTuple):
    id: int
    agent: str
    thread: str
    messages: List[str]
    reply_by_ms: Optional[int]
    nudge: bool
    attempts: int


def _gather(tx, now: int) -> None:
    for waiting in delivery.awaiting_hosted(tx):
        agent, thread = waiting.agent, waiting.thread
        if registry.presence_of(tx, agent) == registry.OFFLINE or registry.webhook_of(tx, agent) is None:
            continue
        rows = tx.execute("SELECT id, messages, outcome, done_ms FROM webhook_posts WHERE agent = ? AND thread = ?",
                          (agent, thread)).fetchall()
        woken = {m for row in rows if row["outcome"] == SENT for m in json.loads(row["messages"])}
        fresh = [m for m in waiting.messages if m not in woken]
        if not fresh:
            continue
        pending = next((row for row in rows if row["outcome"] is None), None)
        if pending is not None:
            merged = list(dict.fromkeys(json.loads(pending["messages"]) + fresh))
            tx.execute("UPDATE webhook_posts SET messages = ?, reply_by_ms = ?, nudge = ? WHERE id = ?",
                       (json.dumps(merged), waiting.reply_by_ms, int(waiting.nudge), pending["id"]))
            continue
        last = max((row["done_ms"] for row in rows if row["outcome"] == SENT), default=None)
        tx.execute("INSERT INTO webhook_posts(agent, thread, messages, reply_by_ms, nudge, attempts, next_at_ms, created_ms) "
                   "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                   (agent, thread, json.dumps(fresh), waiting.reply_by_ms, int(waiting.nudge),
                    now if last is None else max(now, last + DEBOUNCE_MS), now))


def _due(tx, now: int) -> List[Tuple[Pending, Tuple[str, str]]]:
    rows = tx.execute("SELECT id, agent, thread, messages, reply_by_ms, nudge, attempts FROM webhook_posts "
                      "WHERE outcome IS NULL AND next_at_ms <= ? ORDER BY next_at_ms, id", (now,)).fetchall()
    due = []
    for row in rows:
        webhook = registry.webhook_of(tx, row["agent"])
        if webhook is None or registry.presence_of(tx, row["agent"]) == registry.OFFLINE:
            continue
        due.append((Pending(row["id"], row["agent"], row["thread"], json.loads(row["messages"]), row["reply_by_ms"],
                            bool(row["nudge"]), row["attempts"]), webhook))
    return due


def _settle(tx, wake: Pending, failed: Optional[str]) -> None:
    attempt, now = wake.attempts + 1, now_ms()
    outcome = SENT if failed is None else FAILED if attempt >= FAILURES_TO_OFFLINE else None
    retry_at = now + BACKOFF_MS[attempt - 1] if outcome is None else None
    moved = tx.execute("UPDATE webhook_posts SET attempts = ?, outcome = ?, done_ms = ?, next_at_ms = coalesce(?, next_at_ms) "
                       "WHERE id = ? AND outcome IS NULL AND attempts = ?",
                       (attempt, outcome, None if outcome is None else now, retry_at, wake.id, wake.attempts)).rowcount
    if not moved:
        return
    space = registry.card_of(tx, wake.agent)["space"]
    kind = "wake.sent" if failed is None else "wake.failed"
    append(tx, space=space, type=kind, actor="hub", data={"agent": wake.agent, "attempt": attempt}, thread=wake.thread)
    log_event(kind, agent=wake.agent, thread=wake.thread, attempt=attempt, reason=failed)
    if failed is None:
        registry.record_signal(tx, wake.agent, "wake")
    elif outcome == FAILED:
        tx.execute("UPDATE webhook_posts SET outcome = ?, done_ms = ? WHERE agent = ? AND outcome IS NULL",
                   (FAILED, now, wake.agent))
        registry.record_signal(tx, wake.agent, "run_end")
        registry.record_signal(tx, wake.agent, "webhook_fails_3x")


def deliver_wakes(db) -> None:
    with transaction(db) as tx:
        _gather(tx, now_ms())
        due = _due(tx, now_ms())
    for wake, (url, secret) in due:
        instructions = NUDGE_INSTRUCTIONS if wake.nudge else INSTRUCTIONS
        failed = _post(url, secret, _wake(wake.agent, [wake.thread], wake.messages, wake.reply_by_ms, instructions))
        with transaction(db) as tx:
            _settle(tx, wake, failed)


def _register(ctx, body: dict) -> dict:
    agent, url, secret = body["agent"], body["url"], body["secret"]
    with transaction(ctx.db, write=False) as tx:
        card = registry.card_of(tx, agent)
    if card["owner"] != ctx.caller.owner:
        raise PastorError("forbidden", f"{agent} belongs to {card['owner']}",
                          "Register webhooks only for your own hosted agents.")
    if card["kind"] != "hosted_agent":
        raise PastorError("invalid_input", f"$.agent: {agent} is a {card['kind']}, not a hosted agent",
                          "Sessions are reached through their daemon; only hosted agents get a webhook.")
    target(url)
    failed = _post(url, secret, _wake(agent, [], [], None, PING_INSTRUCTIONS))
    if failed is not None:
        raise PastorError("invalid_input", f"$.url: the signed test ping failed: {failed}",
                          "Make the webhook answer a signed POST with 2xx, then register it again.")
    with transaction(ctx.db) as tx:
        presence = registry.set_webhook(tx, agent, url, secret)
    log_event("webhook.registered", agent=agent, presence=presence)
    return {"ok": True}


def _agent_space(tx, ctx, body: dict) -> network.Located:
    return network.located(registry.agent_space(tx, body["agent"]), registry.no_agent(body["agent"]))


ROUTES = [
    {"method": "POST", "path": "/v1/webhook", "scope": _agent_space, "roles": ("owner",), "schema": "webhook@1",
     "handler": _register},
]
