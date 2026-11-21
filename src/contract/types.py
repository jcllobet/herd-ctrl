from typing import Dict, List, Optional, TypedDict


class Recipient(TypedDict):
    kind: str
    id: str


class DataItem(TypedDict):
    schema: str
    value: dict


class Reach(TypedDict, total=False):
    inbound: List[str]
    outbound: List[str]
    interrupt: str
    typical_reply_s: int


class _AgentCardRequired(TypedDict):
    agent: str
    owner: str
    space: str
    kind: str


class AgentCard(_AgentCardRequired, total=False):
    harness: Optional[str]
    name: str
    reach: Reach
    accepts_modes: List[str]


_EnvelopeRequired = TypedDict("_EnvelopeRequired", {
    "id": str, "from": str, "to": List[Recipient], "act": str, "text": str,
})


class Envelope(_EnvelopeRequired, total=False):
    space: str
    thread: Optional[str]
    data: List[DataItem]
    urgency: str
    reply_by_ms: Optional[int]
    ttl_ms: Optional[int]
    in_reply_to: Optional[str]


_MessageRequired = TypedDict("_MessageRequired", {
    "id": str, "space": str, "thread": str, "from": str, "to": List[Recipient], "act": str, "text": str,
    "urgency": str, "seq": int, "sent_ms": int,
})


class Message(_MessageRequired, total=False):
    data: List[DataItem]
    reply_by_ms: Optional[int]
    ttl_ms: Optional[int]
    in_reply_to: Optional[str]


class _ReceiptRequired(TypedDict):
    message: str
    recipient: str
    state: str
    attempts: int
    updated_ms: int


class Receipt(_ReceiptRequired, total=False):
    via: Optional[str]
    waiting_reason: Optional[str]


class Participant(TypedDict):
    agent: str
    role: str


class _ThreadRequired(TypedDict):
    id: str
    space: str
    app: str
    topic: str
    participants: List[Participant]
    created_ms: int


class Thread(_ThreadRequired, total=False):
    decision: Optional[str]


class Budget(TypedDict):
    per_party_messages: int
    deadline_ms: int
    rounds: int


class Decision(TypedDict):
    id: str
    thread: str
    question: str
    mode: str
    mode_set_by: str
    controller: Optional[str]
    phase: str
    budget: Budget
    quota_used: Dict[str, int]
    standing: List[str]
    vetoes: int
    mode_changes: int


class _PlanStepRequired(TypedDict):
    step: int
    agent: str
    does: str


class PlanStep(_PlanStepRequired, total=False):
    refs: List[str]


class DecisionRecord(TypedDict):
    id: str
    decision: str
    decided_by: str
    provisional: bool
    at_ms: int
    plan: List[PlanStep]
    steps_done: List[int]


class TaskPart(TypedDict):
    id: str
    task: str
    goal: str
    done_means: str
    areas: List[str]
    assignee: Optional[str]
    reserved_until_ms: Optional[int]
    needs: List[str]
    status: str
    flag: str
    holder: Optional[str]
    epoch: int
    deadline_ms: Optional[int]
    result: Optional[str]


class PastorEvent(TypedDict):
    id: str
    space: str
    at_ms: int
    type: str
    actor: str
    thread: Optional[str]
    data: dict


class Wake(TypedDict):
    event: str
    agent: str
    threads: List[str]
    messages: List[str]
    reply_by_ms: Optional[int]
    instructions: str


ACTS_BY_MODE = {
    "peers": ("share_context", "propose", "counter", "accept", "amend", "withdraw", "escalate", "change_mode"),
    "debate": ("share_context", "argue", "concede", "change_mode"),
    "first_come": ("share_context", "suggest", "adopt", "reject", "decide", "change_mode"),
    "pareto": ("share_context",),
}
