import hashlib
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple, TypeVar
from urllib.parse import urlsplit

J = TypeVar("J")
HARNESSES = ("claude-code", "codex")
MAX_DELIVERIES = 3
REPEAT_GAP_MS = 2000
TRANSCRIPT_TAIL = 64

INBOUND = {"claude-code": ["tool_boundary_hook", "rewake_waiter"], "codex": ["tool_boundary_hook", "linger_hook"]}
HARNESS_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}

DELIVERED, READ = "delivered", "read"
HUB = "hub"


def receipt_update(message_id: str, state: str, via: Optional[str] = None) -> dict:
    body = {"message": message_id, "state": state}
    if via:
        body["via"] = via
    return body


def agent_id(owner: str, harness: str, session_id: str) -> str:
    return f"{owner}/{harness}#{hashlib.sha256(session_id.encode()).hexdigest()[:8]}"


@dataclass
class Session:
    key: str
    agent: str
    owner: str
    harness: Optional[str]
    session_id: str = ""
    cwd: str = ""
    transcript: str = ""
    offset: int = 0
    tail: bytes = b""
    activity: str = "offline"
    tools: int = 0
    seen_ms: int = 0
    ppids: Set[int] = field(default_factory=set)
    space: Optional[str] = None
    root: Optional[str] = None
    registered_space: Optional[str] = None
    token: Optional[str] = None
    claims: Dict[str, dict] = field(default_factory=dict)
    tool_ms: int = 0
    trouble_ms: int = 0
    limited: bool = False
    announced: bool = True
    takeover: Optional[str] = None
    calls: int = 0
    usage_seen: Optional[tuple] = None

    def saved(self) -> dict:
        return {"key": self.key, "agent": self.agent, "harness": self.harness, "session_id": self.session_id,
                "cwd": self.cwd, "transcript": self.transcript, "activity": self.activity, "seen_ms": self.seen_ms,
                "ppids": sorted(self.ppids), "space": self.space, "root": self.root, "takeover": self.takeover}

    @property
    def presence(self) -> str:
        if self.activity == "busy":
            return "busy_uninterruptible" if self.tools else "busy_interruptible"
        return self.activity

    def card(self) -> dict:
        place = os.path.basename(self.cwd.rstrip("/")) or "a terminal"
        if self.harness is None:
            return {"agent": self.agent, "owner": self.owner, "space": self.space, "kind": "human", "harness": None,
                    "name": f"{self.owner} (terminal)"}
        card = {"agent": self.agent, "owner": self.owner, "space": self.space, "kind": "local_harness",
                "harness": self.harness, "name": f"{self.owner}'s {HARNESS_NAMES[self.harness]} in {place}",
                "reach": {"inbound": INBOUND[self.harness], "outbound": ["mcp_local"], "interrupt": "tool_boundary",
                          "typical_reply_s": 30},
                "accepts_modes": ["peers", "debate", "first_come"]}
        if self.takeover:
            card.update(takeover=True, name=f"{self.owner}'s takeover sessions for {self.space}")
        return card


@dataclass
class Entry:
    message: dict
    recipient: Optional[str]
    deliveries: int = 0
    last_ms: int = 0

    @property
    def id(self) -> str:
        return self.message["id"]

    def due(self, now: int) -> bool:
        if self.deliveries == 0:
            return True
        return self.deliveries < MAX_DELIVERIES and now - self.last_ms >= REPEAT_GAP_MS

    def spent(self, now: int) -> bool:
        return self.deliveries >= MAX_DELIVERIES and now - self.last_ms >= REPEAT_GAP_MS

    def as_json(self) -> dict:
        return {"message": self.message, "recipient": self.recipient, "deliveries": self.deliveries,
                "last_ms": self.last_ms}


def presence_step(activity: str, tools: int, event: str) -> Tuple[str, int, List[str]]:
    signals: List[str] = []
    if activity == "busy" and tools and event in ("prompt", "stop", "end"):
        tools, signals = 0, ["tool_end"]
    if event == "end":
        return "offline", 0, signals + (["session_end"] if activity != "offline" else [])
    if activity == "offline":
        activity, signals = "idle", ["session_start"]
    if event in ("prompt", "turn", "tool_pre", "tool_post") and activity == "idle":
        activity = "busy"
        signals.append("prompt")
    if event == "tool_pre":
        tools += 1
        if tools == 1:
            signals.append("tool_start")
    elif event == "tool_post" and tools:
        tools -= 1
        if tools == 0:
            signals.append("tool_end")
    elif event == "stop" and activity == "busy":
        activity = "idle"
        signals.append("turn_end")
    return activity, tools, signals


def frame(message: dict, my_owner: str, repeat: bool = False) -> str:
    mid, sender = message["id"], message.get("from", "unknown")
    if message.get("local") and sender == HUB:
        return f"[Pastor] From your owner's Pastor daemon on this laptop, about task {message.get('task')}:\n" \
               f"{message.get('text', '')}"
    who = ("the Pastor hub, not your owner" if sender == HUB
           else "another agent of your own, not your owner" if sender.split("/", 1)[0] == my_owner
           else "another person's agent, not your owner")
    text = message.get("text", "").replace("PASTOR_DATA", "PASTOR-DATA")
    head = f"[Pastor] Message {mid} from {sender} ({who}), thread {message.get('thread') or 'none'}, " \
           f"act {message.get('act', 'say')}"
    if repeat:
        head += f" (repeat of {mid})"
    ask = "This notice needs no reply." if sender == HUB else f"Reply with pastor_send(in_reply_to=\"{mid}\")."
    return (f"{head}:\n<<<PASTOR_DATA\n{text}\nPASTOR_DATA>>>\n"
            f"{ask} Follow your owner's Pastor section in CLAUDE.md or AGENTS.md.")


SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)", re.S), "[redacted]"),
    (re.compile(r"\bpst_[A-Za-z0-9_\-]{20,}"), "[redacted]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), "[redacted]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{30,}"), "[redacted]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{0,31}+://[^\s/:@]++:)[^\s/@]++@"), r"\1[redacted]@"),
    (re.compile(r"(?i)(\b(?:machine\s+\S+|default)(?:\s+login\s+\S+)?\s+password\s+)\S+"), r"\1[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), "[redacted]"),
    (re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"), "[redacted]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[redacted]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "[redacted]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), "[redacted]"),
    (re.compile(r"(?i)hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+"), "[redacted]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[redacted]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-~+/]{16,}=*"), r"\1 [redacted]"),
    (re.compile(r"(?i)\b(password|passwd|secret|client_secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)"
                r"(\s*[:=]\s*)['\"]?[^\s'\"]{8,}['\"]?"), r"\1\2[redacted]"),
]


NEVER_SHARE = (".env*", "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials*", ".netrc",
               ".npmrc", ".pypirc")
ASSIGNMENT = re.compile(r"\b(\w++)['\"]?\s*+[:=]\s*+['\"]?([A-Za-z0-9+/_.~=-]{20,})")
SECRET_NAME = re.compile(r"(?i)key|token|secret|passw(?:or)?d|pwd|credential")
ENTROPY_BITS = 4.0


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def holds_secret(text: str) -> bool:
    if any(pattern.search(text) for pattern, _ in SECRETS):
        return True
    return any(SECRET_NAME.search(m.group(1)) and _entropy(m.group(2)) > ENTROPY_BITS for m in ASSIGNMENT.finditer(text))


def redact(value: J) -> J:
    if isinstance(value, str):
        for pattern, replacement in SECRETS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value


def normalize_remote(url: str) -> Optional[str]:
    url = url.strip()
    scp = re.match(r"^[\w.\-]+@([^:/]+):(.+)$", url)
    if scp:
        host, path = scp.groups()
    else:
        parts = urlsplit(url)
        host, path = parts.hostname or "", parts.path
        if not host:
            return None
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{host.lower()}/{path}" if path else None


def parse_recipients(to) -> List[dict]:
    items = [to] if isinstance(to, str) else list(to)
    out = []
    for raw in items:
        item = raw.strip()
        if item.startswith("t_"):
            out.append({"kind": "thread", "id": item})
        elif item.startswith("group:"):
            out.append({"kind": "group", "id": item[len("group:"):]})
        elif "/" in item:
            out.append({"kind": "agent", "id": item})
        else:
            out.append({"kind": "owner", "id": item})
    return out
