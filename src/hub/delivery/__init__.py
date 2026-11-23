import json
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import boardlink
from hub import network, registry
from hub.db import transaction
from hub.delivery import receipts as chart
from hub.delivery import threads, wakes
from hub.delivery.threads import (ROUTES as THREAD_ROUTES, board_actor, by_board_root, call, derived_id, digest, index_thread, join, own_key,
                                  open_thread, open_with, opening_space, own_id, own_post, participants, thread_view)
from hub.events import append
from contract.platform import PastorError, log_event, now_ms

HUB = network.HUB
HUB_CARD = {"agent": HUB, "owner": HUB, "name": "Pastor hub"}
NOTICE_SCHEMA = "pastor.notice@1"
NUDGE = "nudge"
DEFAULT_TTL_MS = 60 * 60 * 1000
DEFAULT_ASK_REPLY_MS = 10 * 60 * 1000
NUDGE_GRACE_MS = 60 * 1000
INBOX_LIMIT = 100
TEXT_CACHE_MS = 7 * 24 * 60 * 60 * 1000
TEXT_KEPT_OPEN_MS = 30 * 24 * 60 * 60 * 1000
FORGET_BATCH = 500
FOLLOWERS: List[Callable[..., object]] = []

ANSWERED_PATH = ("DELIVER", "READ", "ANSWER")

REPOSITORY_EVENTS = frozenset({
    "agent.joined", "agent.left", "agent.presence", "thread.opened", "thread.participant_joined",
    "thread.participant_left", "thread.closed", "message.sent", "receipt.updated", "decision.opened", "decision.act",
    "decision.mode_changed", "decision.escalated", "decision.vetoed", "decision.reopened", "decision.timed_out",
    "decision.closed", "decision.made", "decision.step_done", "owner.decision", "report.delivered", "wake.sent",
    "wake.failed", "wake.queued", "wake.handed", "wake.claimed", "wake.expired", "task.ready", "task.claimed",
    "task.slice_ended", "task.checkin", "task.completed", "task.blocked", "task.paused", "task.resumed", "task.taken",
    "task.failed", "task.canceled", "record.posted", "ask.updated", "intent.granted", "intent.denied", "intent.released",
    "intent.parked", "intent.moved", "intent.freed", "task.moved", "suggestion.created", "suggestion.updated",
    "task.offered", "handoff.offered", "handoff.claimed", "handoff.vetoed", "handoff.closed", "handoff.expired",
    "takeover.started", "takeover.ended",
})
PEOPLE_ONLY = frozenset({"suggestion.created", "suggestion.updated"})
TASK_READY = "task_ready"
OWN_ASKS = "m.thread IN (SELECT thread FROM asks WHERE asker = ?)"


def _answered_chain() -> Tuple[str, ...]:
    states = [chart.INITIAL]
    for event in ANSWERED_PATH:
        states.append(chart.next(states[-1], event))
    return tuple(states)


CHAIN = _answered_chain()
SENT, DELIVERED, READ, ACKED = CHAIN
EXPIRED = chart.next(SENT, "TTL_PASSES")
UNANSWERED = chart.next(DELIVERED, "REPLY_DEADLINE_AFTER_NUDGE")
DROPPED = chart.next(SENT, "DROP")
ENDINGS = {EXPIRED: "TTL_PASSES", UNANSWERED: "REPLY_DEADLINE_AFTER_NUDGE"}

NOTICE_TEXT = {
    EXPIRED: "Not delivered: your message {id} to {names} expired before any of their sessions took it, "
             "so they never saw it.",
    UNANSWERED: "No answer: your message {id} to {names} got no reply by its deadline, even after a reminder.",
    DROPPED: "Not delivered: your message {id} to {names} was dropped because {reason}.",
    NUDGE: "Reminder: message {id} from {sender} is waiting for your reply. Answer with "
           "pastor_send(in_reply_to=\"{id}\"), or call pastor_inbox to read it again.",
    TASK_READY: "Task {task} is ready in {space}: {title}. Claim it with pastor_task(action=\"claim\", task=\"{task}\").",
}


class Held(NamedTuple):
    message: str
    recipient: str
    state: str
    via: Optional[str]
    attempts: int
    nudged: int
    updated_ms: int
    space: str
    thread: str
    sender: str


class Waiting(NamedTuple):
    agent: str
    thread: str
    messages: List[str]
    reply_by_ms: Optional[int]
    nudge: bool


class Due(NamedTuple):
    at: int
    kind: str
    held: Held


HELD = ("SELECT r.message, r.recipient, r.state, r.via, r.attempts, r.nudged, r.updated_ms, m.space, m.thread, "
        "m.sender{extra} FROM receipts r JOIN messages m ON m.id = r.message ")


def _held(row) -> Held:
    return Held(*tuple(row)[:len(Held._fields)])


def _waiting_reason(tx, held: Held) -> Optional[str]:
    if held.state != SENT:
        return None
    if "/" in held.recipient:
        states = [registry.shown_of(tx, held.recipient)]
    else:
        states = [known.shown for known in registry.agents_in(tx, held.space) if known.owner == held.recipient]
    reasons = [registry.waiting_reason(state) for state in states] or [registry.OFFLINE]
    return None if None in reasons else min(reasons, key=registry.REASONS.index)


def _receipt(tx, held: Held) -> dict:
    return {"message": held.message, "recipient": held.recipient, "state": held.state, "attempts": held.attempts,
            "updated_ms": held.updated_ms, "via": held.via, "waiting_reason": _waiting_reason(tx, held)}


def _restate(tx, agent: str, before: str, after: str) -> None:
    if registry.waiting_reason(before) == registry.waiting_reason(after):
        return
    for row in tx.execute(HELD.format(extra="") + "WHERE r.recipient = ? AND r.state = ?", (agent, SENT)).fetchall():
        held = _held(row)
        append(tx, space=held.space, type="receipt.updated", actor=HUB, data=_receipt(tx, held), thread=held.thread)


def _stored(tx, message: str, space: str) -> Optional[dict]:
    row = tx.execute("SELECT body FROM messages WHERE id = ? AND space = ?", (message, space)).fetchone()
    return json.loads(row["body"]) if row else None


def replayed(row, caller, what: str, id: str) -> bool:
    if row is None:
        return False
    if (row["space"], row["sender"]) != (caller.space, caller.agent):
        raise PastorError("invalid_state", f"{what} id {id} is taken", "Send with a new id.")
    return True


def _receipts(tx, message: str) -> List[dict]:
    rows = tx.execute(HELD.format(extra="") + "WHERE r.message = ? ORDER BY r.rowid", (message,))
    return [_receipt(tx, _held(row)) for row in rows]


def _save(tx, held: Held, actor: str) -> Held:
    tx.execute("UPDATE receipts SET state = ?, via = ?, attempts = ?, nudged = ?, updated_ms = ? "
               "WHERE message = ? AND recipient = ?",
               (held.state, held.via, held.attempts, held.nudged, held.updated_ms, held.message, held.recipient))
    append(tx, space=held.space, type="receipt.updated", actor=actor, data=_receipt(tx, held), thread=held.thread)
    return held


def _step(tx, held: Held, event: str, actor: str, via: Optional[str] = None) -> Held:
    state = chart.next(held.state, event)
    if state is None:
        raise PastorError("invalid_state", f"the receipt of {held.recipient} for {held.message} is {held.state}, "
                          f"and {event} does not apply", "Read the receipt; it moves sent, delivered, read, acked.")
    delivered = event == "DELIVER"
    if delivered:
        wakes.delivered(tx, held.message, held.recipient)
    return _save(tx, held._replace(state=state, via=via if delivered else held.via,
                                   attempts=held.attempts + (1 if delivered else 0), updated_ms=now_ms()), actor)


def _walk(tx, held: Held, target: str, actor: str, via: Optional[str] = None, *, from_sent: bool) -> Held:
    if held.state not in CHAIN:
        raise PastorError("invalid_state", f"{held.message} already ended {held.state} for {held.recipient}",
                          "Nothing more can happen to this receipt.")
    have, want = CHAIN.index(held.state), CHAIN.index(target)
    if have >= want:
        return held
    if held.state == SENT and not from_sent:
        raise PastorError("invalid_state", f"{held.message} is not delivered to {held.recipient} yet",
                          "Report delivered, with how it reached the session, before read or acked.")
    for event in ANSWERED_PATH[have:want]:
        held = _step(tx, held, event, actor, via)
    return held


def _drop(tx, held: Held, reason: str, actor: str) -> None:
    _step(tx, held, "DROP", actor)
    if held.sender != HUB and network.member_of(tx, network.owner_of(held.sender)):
        text = NOTICE_TEXT[DROPPED].format(id=held.message, names=held.recipient, reason=reason)
        data = [{"schema": NOTICE_SCHEMA, "value": {"notice": DROPPED, "message": held.message,
                                                    "recipients": [held.recipient], "reason": reason}}]
        notify(tx, thread=held.thread, space=held.space, to=[held.sender], text=text, data=data)
    log_event("delivery.dropped", message=held.message, recipient=held.recipient, reason=reason)


def _drop_to(tx, login: str) -> None:
    rows = tx.execute(HELD.format(extra="") + "WHERE r.state = ? AND (r.recipient = ? OR r.recipient IN "
                      "(SELECT id FROM agents WHERE owner = ?))", (SENT, login, login)).fetchall()
    for held in map(_held, rows):
        reason = network.refusal(tx, held.space, [held.sender, held.recipient])
        if reason:
            _drop(tx, held, reason, HUB)


def may_stream(tx, caller, event: dict) -> bool:
    people = caller.role in ("owner", "frontend")
    if event["space"] == network.SPACE:
        return event["type"] in network.EVENTS or (event["type"] in PEOPLE_ONLY and people
                                                   and network.owner_of(event["data"].get("by") or "") == caller.owner)
    if event["type"] not in REPOSITORY_EVENTS or not network.can_read(tx, caller.owner, event["space"]):
        return False
    if event["type"] in PEOPLE_ONLY:
        return people
    if event["type"] != "message.sent" or caller.role == "frontend":
        return True
    return network.refusal(tx, event["space"], [event["data"]["from"], caller.agent], event["data"]["sent_ms"]) is None


def _recipient_names(caller) -> Tuple[str, str]:
    return (caller.agent, caller.owner if caller.role == "agent" else caller.agent)


def _find(tx, caller, message: str) -> Optional[Held]:
    agent, owner = _recipient_names(caller)
    row = tx.execute(HELD.format(extra="") + f"WHERE r.message = ? AND r.recipient IN (?, ?) AND "
                     f"(m.space = ? OR {OWN_ASKS}) ORDER BY r.recipient = ? DESC LIMIT 1",
                     (message, agent, owner, caller.space, agent, agent)).fetchone()
    return _held(row) if row else None


def _address(recipient: str) -> dict:
    return {"kind": "agent" if "/" in recipient else "owner", "id": recipient}


def _typical_ms(tx, recipient: str) -> int:
    if "/" not in recipient:
        return 0
    return int((registry.card_of(tx, recipient).get("reach") or {}).get("typical_reply_s") or 0) * 1000


def _grace_ms(tx, recipient: str) -> int:
    return max(NUDGE_GRACE_MS, _typical_ms(tx, recipient))


class _Scope(NamedTuple):
    sender: str
    owner: str
    space: str
    thread: Optional[dict]


def _to_agent(tx, name: str, scope: _Scope) -> List[str]:
    return [name]


def _to_owner(tx, name: str, scope: _Scope) -> List[str]:
    if name == scope.owner:
        raise PastorError("invalid_input", f"$.to: {name} is your own owner",
                          "Address your owner's other sessions by agent id.")
    return [name]


def _to_thread(tx, name: str, scope: _Scope) -> List[str]:
    if scope.thread is None or scope.thread["id"] != name:
        raise PastorError("invalid_input", "$.to: a thread recipient must be the message's own thread",
                          "Set thread to the same id, or leave it out.")
    return [p["agent"] for p in scope.thread["participants"]]


def _to_group(tx, name: str, scope: _Scope) -> List[str]:
    if name != scope.space:
        raise PastorError("not_found", f"no group {name}", f"A group is a space: send to group {scope.space}.")
    return [known.agent for known in registry.agents_in(tx, scope.space) if known.presence != registry.OFFLINE]


RESOLVE = {"agent": _to_agent, "owner": _to_owner, "thread": _to_thread, "group": _to_group}


def _recipients(tx, to: Sequence[dict], scope: _Scope) -> List[str]:
    found: List[str] = []
    for address in to:
        found += RESOLVE[address["kind"]](tx, address["id"], scope)
    recipients = [name for name in dict.fromkeys(found) if name != scope.sender]
    if not recipients:
        raise PastorError("invalid_input", "$.to: names nobody but the sender", "Name another agent, owner or thread.")
    return recipients


def _topic(text: str, act: str) -> str:
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    return (first[:77] + "...") if len(first) > 80 else (first or act)


def _place(tx, scope: _Scope, recipients: List[str], envelope: dict) -> str:
    sender = scope.sender
    if scope.thread is None:
        parties = [sender]
        for name in recipients:
            live = [name] if "/" in name else registry.live_sessions(tx, owner=name, space=scope.space)
            parties += [agent for agent in live if agent not in parties]
        return threads.open_thread(tx, space=scope.space, app="chat", topic=_topic(envelope["text"], envelope["act"]),
                                   opened_by=sender, parties=parties,
                                   id=derived_id(tx, "t_", scope.space, sender, envelope["id"]))["id"]
    inside = {p["agent"] for p in scope.thread["participants"]}
    for name in [sender] + [r for r in recipients if "/" in r]:
        if name not in inside:
            threads.join(tx, thread=scope.thread["id"], space=scope.space, agent=name, role="party")
    return scope.thread["id"]


def compose(tx, *, id: str, space: str, thread: str, sender: str, to: List[dict], act: str, text: str,
            urgency: str, data: Optional[list], reply_by_ms: Optional[int], ttl_ms: Optional[int],
            in_reply_to: Optional[str]) -> dict:
    last = tx.execute("SELECT max(seq), max(sent_ms) FROM messages WHERE thread = ?", (thread,)).fetchone()
    sent_ms = max(now_ms(), last[1] or 0)
    message = {"id": id, "space": space, "thread": thread, "from": sender, "to": to, "act": act, "text": text,
               "urgency": urgency, "seq": (last[0] or 0) + 1, "sent_ms": sent_ms, "reply_by_ms": reply_by_ms,
               "ttl_ms": ttl_ms if ttl_ms is not None else sent_ms + DEFAULT_TTL_MS, "in_reply_to": in_reply_to}
    if data:
        message["data"] = data
    return message


def _store(tx, message: dict, recipients: Sequence[str], board_id: Optional[str]) -> dict:
    last = tx.execute("SELECT max(seq), max(sent_ms) FROM messages WHERE thread = ?", (message["thread"],)).fetchone()
    message["seq"] = (last[0] or 0) + 1
    message["sent_ms"] = max(message["sent_ms"], last[1] or 0)
    tx.execute("INSERT INTO messages(id, space, thread, seq, sender, act, urgency, in_reply_to, reply_by_ms, ttl_ms, "
               "sent_ms, body, board_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (message["id"], message["space"], message["thread"], message["seq"], message["from"], message["act"],
                message["urgency"], message["in_reply_to"], message["reply_by_ms"], message["ttl_ms"],
                message["sent_ms"], json.dumps(message, ensure_ascii=False), board_id))
    tx.executemany("INSERT INTO receipts(message, recipient, state, updated_ms) VALUES (?, ?, ?, ?)",
                   [(message["id"], name, SENT, message["sent_ms"]) for name in recipients])
    append(tx, space=message["space"], type="message.sent", actor=message["from"], data=message,
           thread=message["thread"])
    for name in recipients:
        if "/" in name and registry.card_of(tx, name).get("kind") == "local_harness":
            wakes.queue(tx, agent=name, space=message["space"], thread=message["thread"], reason=wakes.MESSAGE,
                        message=message["id"], deadline_ms=message["ttl_ms"])
    receipts = _receipts(tx, message["id"])
    for receipt in receipts:
        append(tx, space=message["space"], type="receipt.updated", actor=HUB, data=receipt, thread=message["thread"])
    return {"message": message, "receipts": receipts}


def _reply_by(tx, envelope: dict, recipients: List[str], sent_ms: int) -> Optional[int]:
    asked = envelope.get("reply_by_ms")
    if asked is None and envelope["act"] != "ask":
        return None
    floor = sent_ms + max(_typical_ms(tx, name) for name in recipients)
    return max(asked if asked is not None else sent_ms + DEFAULT_ASK_REPLY_MS, floor)


def send(tx, caller, envelope: dict) -> dict:
    if envelope["from"] != caller.agent:
        raise PastorError("forbidden", f"{caller.agent} cannot send as {envelope['from']}", "Set from to your own agent id.")
    space = caller.space
    if envelope.get("space") is not None and registry.normalize_space(envelope["space"]) != space:
        raise PastorError("forbidden", f"{caller.agent} sends only in {space}", "Leave out space, or name your own.")
    earlier = tx.execute("SELECT body, space, sender FROM messages WHERE id = ?", (envelope["id"],)).fetchone()
    if replayed(earlier, caller, "message", envelope["id"]):
        return {"message": json.loads(earlier["body"]), "receipts": _receipts(tx, envelope["id"])}
    if envelope["act"] == "system":
        raise PastorError("forbidden", "act system is the hub's own", "Use say, ask, answer or another act.")
    original = _stored(tx, envelope["in_reply_to"], space) if envelope.get("in_reply_to") else None
    if envelope.get("in_reply_to") and original is None:
        raise PastorError("not_found", f"no message {envelope['in_reply_to']} to reply to",
                          "Use the id from the [Pastor] frame of the message you answer.")
    named = [a["id"] for a in envelope["to"] if a["kind"] == "thread"]
    thread = envelope.get("thread") or (named[0] if named else None) or (original["thread"] if original else None)
    scope = _Scope(caller.agent, caller.owner, space, threads.thread_view(tx, thread, space) if thread else None)
    recipients = _recipients(tx, envelope["to"], scope)
    for name in recipients:
        refused = network.reach(tx, space, caller.agent, name)
        if refused is not None:
            raise refused
    message = compose(tx, id=envelope["id"], space=space, thread=_place(tx, scope, recipients, envelope),
                      sender=caller.agent, to=envelope["to"], act=envelope["act"], text=envelope["text"],
                      urgency=envelope.get("urgency") or "normal", data=envelope.get("data"), reply_by_ms=None,
                      ttl_ms=envelope.get("ttl_ms"), in_reply_to=envelope.get("in_reply_to"))
    message["reply_by_ms"] = _reply_by(tx, envelope, recipients, message["sent_ms"])
    result = post(tx, message, recipients)
    if original is not None:
        held = _find(tx, caller, original["id"])
        if held is not None and held.state in CHAIN:
            _walk(tx, held, ACKED, caller.agent, from_sent=True)
    return result


def notify(tx, *, thread: str, space: str, to: Sequence[str], text: str, data: Optional[list] = None,
           reply_by_ms: Optional[int] = None, urgency: str = "interrupt") -> dict:
    return notice(tx, thread=thread, space=space, recipients=network.reachable(tx, space, HUB, to), text=text,
                  data=data, reply_by_ms=reply_by_ms, urgency=urgency)


def notice(tx, *, thread: str, space: str, recipients: Sequence[str], text: str, data: Optional[list] = None,
           reply_by_ms: Optional[int] = None, urgency: str = "interrupt") -> dict:
    registry.register_agent(tx, HUB_CARD, "owner")
    seq = (tx.execute("SELECT max(seq) FROM messages WHERE thread = ?", (thread,)).fetchone()[0] or 0) + 1
    id = derived_id(tx, "n_", thread, str(seq), text, ",".join(recipients))
    message = compose(tx, id=id, space=space, thread=thread, sender=HUB,
                      to=[_address(name) for name in recipients], act="system", text=text, urgency=urgency,
                      data=data, reply_by_ms=reply_by_ms, ttl_ms=None, in_reply_to=None)
    return post(tx, message, recipients)


def store_pending(tx, board_id: str) -> dict:
    return _store(tx, *tx.board_pending.pop(board_id), board_id)


def post(tx, message: dict, recipients: Sequence[str]) -> dict:
    root = threads.thread_row(tx, message["thread"], message["space"])["board_root"]
    posted = call(tx, "post", re=root, text=message["text"] or f"({message['act']})",
                  profile=registry.board_profile(tx, message["from"]), **own_post(tx, message["id"]))
    tx.board_pending[posted["id"]] = (message, list(recipients))
    if tx.draining:
        return {"message": message, "receipts": []}
    for follow in FOLLOWERS:
        follow(tx)
    return {"message": _stored(tx, message["id"], message["space"]), "receipts": _receipts(tx, message["id"])}


def on_post(follow: Callable[..., object]) -> None:
    FOLLOWERS.append(follow)


def _known(tx, space: str, board_id: str) -> bool:
    return tx.execute("SELECT 1 FROM messages WHERE board_id = ? AND space = ? UNION ALL SELECT 1 FROM work_records r "
                      "JOIN tasks t ON t.id = r.task WHERE r.board_message = ? AND t.space = ?",
                      (board_id, space, board_id, space)).fetchone() is not None


def ingest(tx, space: str, board_message: dict) -> None:
    board_id = board_message["id"]
    if board_id in tx.board_pending:
        store_pending(tx, board_id)
        return
    thread = by_board_root(tx, space, board_message.get("re") or board_id)
    is_root = board_message.get("re") is None
    if thread is None or (is_root and thread["app"] != "chat") or _known(tx, space, board_id) or own_id(tx, board_message):
        return
    author = board_actor(tx, space, board_message.get("by"))
    if author.kind != "reader":
        log_event("board.message_skipped", board_id=board_id, why="an author who is not a member reading " + space)
        return
    deliver_board(tx, space, thread, board_message, author.identity, board_message["text"])


def deliver_board(tx, space: str, thread, board_message: dict, author: str, text: str) -> None:
    board_id = board_message["id"]
    named = [registry.identity_of_profile(tx, actor.split("+", 1)[1])
             for actor in boardlink.decode_mentions(board_message["text"]) if "+" in actor]
    controller = tx.execute("SELECT controller FROM tasks WHERE id = ?", (thread["id"],)).fetchone()
    found = [name for name in named if name] + ([controller["controller"]] if controller and controller["controller"]
                                                else [])
    recipients = [name for name in network.reachable(tx, space, author, found) if name != author]
    for name in [name for name in [author] + recipients if "/" in name]:
        try:
            join(tx, thread=thread["id"], space=space, agent=name, role="party")
        except PastorError as exc:
            log_event("board.join_skipped", thread=thread["id"], agent=name, error=exc.code)
    message = compose(tx, id=f"b_{board_id}", space=space, thread=thread["id"], sender=author,
                      to=[{"kind": "thread", "id": thread["id"]}], act="say", text=text[:4000],
                      urgency="normal", data=None, reply_by_ms=None, ttl_ms=None, in_reply_to=None)
    log_event("thread.delivered", thread=thread["id"], board_id=board_id, recipients=len(recipients))
    _store(tx, message, recipients, board_id)


def amend(tx, space: str, board_message: dict) -> None:
    text = "" if board_message.get("deleted") else (board_message.get("text") or "")[:4000]
    row = tx.execute("SELECT id, thread, body FROM messages WHERE board_id = ? AND space = ?",
                     (board_message["id"], space)).fetchone()
    if row is not None:
        tx.execute("UPDATE messages SET body = json_set(body, '$.text', ?) WHERE id = ?", (text, row["id"]))
        tx.execute("UPDATE events SET data = json_set(data, '$.text', ?) WHERE space = ? AND thread = ? AND "
                   "type = 'message.sent' AND json_extract(data, '$.id') = ?", (text, space, row["thread"], row["id"]))
    thread = by_board_root(tx, space, board_message["id"])
    if thread is not None:
        topic = (text.strip().splitlines() or [""])[0][:200] or "(deleted on Board)"
        _retitle_offers(tx, space, thread["id"], topic)
        tx.execute("UPDATE threads SET topic = ? WHERE id = ?", (topic, thread["id"]))
        tx.execute("UPDATE tasks SET title = ? WHERE id = ?", (topic, thread["id"]))
        tx.execute("UPDATE events SET data = json_set(data, '$.topic', ?) WHERE thread = ? AND type = 'thread.opened'",
                   (topic, thread["id"]))
        tx.execute("UPDATE events SET data = json_set(data, '$.title', ?) WHERE thread = ? AND type LIKE 'task.%'",
                   (topic, thread["id"]))
    log_event("board.message_amended", board_id=board_message["id"], deleted=bool(board_message.get("deleted")))


def offer_text(task: str, space: str, title: str) -> str:
    return NOTICE_TEXT[TASK_READY].format(task=task, space=space, title=title)


def _retitle_offers(tx, space: str, thread: str, title: str) -> None:
    for row in tx.execute("SELECT id, body FROM messages WHERE thread = ? AND sender = ?", (thread, HUB)).fetchall():
        offered = [item["value"] for item in json.loads(row["body"]).get("data", [])
                   if item.get("schema") == NOTICE_SCHEMA and item["value"].get("notice") == TASK_READY]
        if not offered:
            continue
        text = offer_text(offered[0]["task"], space, title)
        tx.execute("UPDATE messages SET body = json_set(body, '$.text', ?) WHERE id = ?", (text, row["id"]))
        tx.execute("UPDATE events SET data = json_set(data, '$.text', ?) WHERE thread = ? AND type = 'message.sent' "
                   "AND json_extract(data, '$.id') = ?", (text, thread, row["id"]))


def frame(message: dict, owner: str, repeat: bool = False) -> str:
    mid, sender = message["id"], message["from"]
    who = ("the Pastor hub, not your owner" if sender == HUB
           else "another agent of your own, not your owner" if sender.split("/", 1)[0] == owner
           else "another person's agent, not your owner")
    text = message["text"].replace("PASTOR_DATA", "PASTOR-DATA")
    head = f"[Pastor] Message {mid} from {sender} ({who}), thread {message['thread']}, act {message['act']}"
    if repeat:
        head += f" (repeat of {mid})"
    ask = "This notice needs no reply." if sender == HUB else f"Reply with pastor_send(in_reply_to=\"{mid}\")."
    return (f"{head}:\n<<<PASTOR_DATA\n{text}\nPASTOR_DATA>>>\n"
            f"{ask} Follow your owner's Pastor section in CLAUDE.md or AGENTS.md.")


def _entry(message: dict, owner: str, repeat: bool) -> dict:
    entry = {"id": message["id"], "thread": message["thread"], "seq": message["seq"], "from": message["from"],
             "act": message["act"], "sent_ms": message["sent_ms"], "in_reply_to": message.get("in_reply_to"),
             "reply_by_ms": message.get("reply_by_ms"), "repeat": repeat, "framed": frame(message, owner, repeat)}
    if "data" in message:
        entry["data"] = message["data"]
    return entry


def inbox(tx, caller, after_seq=None, thread=None, via: str = "poll") -> list:
    agent, owner = _recipient_names(caller)
    where, args = ["r.recipient IN (?, ?)", f"(m.space = ? OR {OWN_ASKS})"], [agent, owner, caller.space, agent]
    if after_seq is None:
        where.append("(r.state IN (?, ?) OR (r.state = ? AND r.nudged = 1))")
        args += [SENT, DELIVERED, READ]
    else:
        where.append("m.seq > ?")
        args.append(after_seq)
    if thread is not None:
        threads.thread_row(tx, thread, caller.space)
        where.append("m.thread = ?")
        args.append(thread)
    rows = tx.execute(HELD.format(extra=", m.body") + "WHERE " + " AND ".join(where) +
                      " ORDER BY m.sent_ms, m.rowid, r.recipient = ? DESC LIMIT ?",
                      (*args, agent, INBOX_LIMIT)).fetchall()
    entries, seen = [], set()
    for row in rows:
        held = _held(row)
        if held.message in seen:
            continue
        seen.add(held.message)
        reason = network.refusal(tx, held.space, [held.sender, held.recipient], json.loads(row["body"])["sent_ms"])
        if reason:
            if held.state == SENT:
                _drop(tx, held, reason, caller.agent)
            continue
        if held.state == SENT:
            _step(tx, held, "DELIVER", caller.agent, via)
        entries.append(_entry(json.loads(row["body"]), caller.owner, held.state not in (SENT, EXPIRED)))
    return entries


def mark(tx, caller, message: str, state: str, via=None) -> dict:
    if state not in CHAIN[1:]:
        raise PastorError("invalid_input", f"$.state: must be one of {', '.join(CHAIN[1:])}")
    held = _find(tx, caller, message)
    if held is None:
        raise PastorError("not_found", f"no receipt for {caller.agent} on {message}",
                          "Mark only messages sent to you, by the id in their frame.")
    if state != DELIVERED:
        return _receipt(tx, _walk(tx, held, state, caller.agent, from_sent=False))
    if via is None:
        raise PastorError("invalid_input", "$.via: required when state is delivered",
                          "Say how the message reached the session, such as tool_boundary_hook.")
    if registry.presence_of(tx, caller.agent) == registry.OFFLINE:
        raise PastorError("invalid_state", f"{caller.agent} is offline, so nothing is delivered to it",
                          "Send session_start (or let the webhook answer) before reporting a delivery.")
    if held.state == DELIVERED:
        return _receipt(tx, _save(tx, held._replace(via=via, attempts=held.attempts + 1, updated_ms=now_ms()),
                                  caller.agent))
    return _receipt(tx, _walk(tx, held, DELIVERED, caller.agent, via, from_sent=True))


def _due(tx, at: str, where: str, args: tuple, kind: str) -> List[Due]:
    rows = tx.execute(HELD.format(extra=f", {at} AS at") + "WHERE " + where, args)
    return [Due(row["at"], kind, _held(row)) for row in rows]


def _tell(tx, kind: str, message: str, space: str, recipients: List[str], now: int) -> None:
    original = _stored(tx, message, space)
    data = [{"schema": NOTICE_SCHEMA, "value": {"notice": kind, "message": message, "recipients": recipients}}]
    text = NOTICE_TEXT[kind].format(id=message, names=", ".join(recipients), sender=original["from"])
    if kind == NUDGE:
        notify(tx, thread=original["thread"], space=space, to=recipients, text=text, data=data,
               reply_by_ms=now + max(_grace_ms(tx, name) for name in recipients))
    elif original["from"] != HUB:
        notify(tx, thread=original["thread"], space=space, to=[original["from"]], text=text, data=data)


def expire_due(db) -> None:
    with transaction(db) as tx:
        now = now_ms()
        waiting = (DELIVERED, READ, HUB)
        due = (_due(tx, "m.ttl_ms", "r.state = ? AND m.ttl_ms <= ?", (SENT, now), EXPIRED)
               + _due(tx, "m.reply_by_ms", "r.state IN (?, ?) AND m.sender <> ? AND r.nudged = 0 "
                      "AND m.reply_by_ms <= ?", (*waiting, now), NUDGE)
               + [d._replace(at=d.held.updated_ms + _grace_ms(tx, d.held.recipient)) for d in _due(
                   tx, "r.updated_ms", "r.state IN (?, ?) AND m.sender <> ? AND r.nudged = 1 AND r.updated_ms <= ?",
                   (*waiting, now - NUDGE_GRACE_MS), UNANSWERED)])
        told: Dict[Tuple[str, str, str], List[str]] = {}
        for item in sorted((d for d in due if d.at <= now), key=lambda d: (d.at, d.held.message)):
            held = item.held
            if item.kind == NUDGE:
                tx.execute("UPDATE receipts SET nudged = 1, updated_ms = ? WHERE message = ? AND recipient = ?",
                           (now, held.message, held.recipient))
            else:
                _step(tx, held, ENDINGS[item.kind], HUB)
            told.setdefault((item.kind, held.message, held.space), []).append(held.recipient)
        for (kind, message, space), recipients in told.items():
            _tell(tx, kind, message, space, recipients, now)


def wake_to_resume(tx, task) -> None:
    wakes.queue(tx, agent=task["paused_by"], space=task["space"], thread=task["id"], reason=wakes.RESUME,
                task=task["id"], due_ms=task["resets_at_ms"], deadline_ms=task["park_deadline_ms"])


def watch_wakes(tx, now: int) -> None:
    log_event("watch.requeue", at=now)
    wakes.requeue_due(tx, now)
    for wake in wakes.expire_due(tx, now):
        owner = network.owner_of(wake["agent"])
        if wake["reason"] in (wakes.ASK, wakes.HANDOFF) or not network.member_of(tx, owner):
            continue
        what = f"message {wake['message']}" if wake["message"] else f"resuming task {wake['task']}"
        notify(tx, thread=wake["thread"], space=wake["space"], to=[owner], urgency="normal",
               text=f"Not woken: {wake['agent']} did not take wake {wake['wake']} for {what} before its deadline, "
                    f"after {wake['deliveries']} deliveries.",
               data=[{"schema": NOTICE_SCHEMA, "value": {"notice": "wake_expired", "wake": wake["wake"],
                                                         "agent": wake["agent"]}}])


def forget_text(db, now: Optional[int] = None) -> None:
    now = now_ms() if now is None else now
    with transaction(db) as tx:
        rows = tx.execute("SELECT id, thread FROM messages m WHERE json_extract(body, '$.text') <> '' AND (sent_ms <= ? "
                          "OR (sent_ms <= ? AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.message = m.id AND "
                          "r.state IN (?, ?, ?)))) LIMIT ?",
                          (now - TEXT_KEPT_OPEN_MS, now - TEXT_CACHE_MS, SENT, DELIVERED, READ, FORGET_BATCH)).fetchall()
        for row in rows:
            tx.execute("UPDATE messages SET body = json_set(body, '$.text', '') WHERE id = ?", (row["id"],))
            tx.execute("UPDATE events SET data = json_set(data, '$.text', '') WHERE thread = ? AND type = 'message.sent' "
                       "AND json_extract(data, '$.id') = ?", (row["thread"], row["id"]))
        if rows:
            log_event("delivery.text_forgotten", messages=len(rows))


def awaiting_hosted(tx) -> List[Waiting]:
    rows = tx.execute(HELD.format(extra=", m.reply_by_ms, m.sent_ms, m.body") + "WHERE r.state = ? AND "
                      "instr(r.recipient, '/') > 0 ORDER BY m.sent_ms, m.rowid", (SENT,)).fetchall()
    hosted: Dict[str, bool] = {}
    found: Dict[Tuple[str, str], Waiting] = {}
    for row in rows:
        held = _held(row)
        agent = held.recipient
        if agent not in hosted:
            hosted[agent] = registry.card_of(tx, agent).get("kind") == "hosted_agent"
        if not hosted[agent]:
            continue
        reason = network.refusal(tx, held.space, [held.sender, agent], row["sent_ms"])
        if reason:
            _drop(tx, held, reason, HUB)
            continue
        nudge = any(item.get("schema") == NOTICE_SCHEMA and item["value"].get("notice") == NUDGE
                    for item in json.loads(row["body"]).get("data", []))
        was = found.get((agent, held.thread)) or Waiting(agent, held.thread, [], None, False)
        deadlines = [d for d in (was.reply_by_ms, row["reply_by_ms"]) if d is not None]
        found[(agent, held.thread)] = Waiting(agent, held.thread, was.messages + [held.message],
                                              min(deadlines) if deadlines else None, was.nudge or nudge)
    return list(found.values())


def _next_wake_route(ctx, _body) -> Optional[dict]:
    named = ctx.query.get("agent")
    if named and named != ctx.caller.agent:
        raise PastorError("forbidden", f"{ctx.caller.agent} reads only its own wakes", "Leave out agent, or name yourself.")
    with transaction(ctx.db) as tx:
        return wakes.next_for(tx, ctx.caller.agent)


def _send_route(ctx, envelope: dict) -> dict:
    with transaction(ctx.db) as tx:
        return send(tx, ctx.caller, envelope)


def _inbox_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return {"messages": inbox(tx, ctx.caller, body.get("after_seq"), body.get("thread"))}


def _receipts_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return mark(tx, ctx.caller, body["message"], body["state"], body.get("via"))


ROUTES = THREAD_ROUTES + [
    {"method": "POST", "path": "/v1/send", "scope": "own",
     "roles": ("agent", "hosted"), "schema": "envelope@1", "handler": _send_route},
    {"method": "POST", "path": "/v1/inbox", "scope": "own", "roles": ("agent", "hosted"), "schema": "inbox_request@1",
     "handler": _inbox_route},
    {"method": "POST", "path": "/v1/receipts", "scope": "own",
     "roles": ("agent", "hosted"), "schema": "receipt_update@1", "handler": _receipts_route},
    {"method": "GET", "path": "/v1/wakes/next", "scope": "own", "roles": ("agent", "hosted"), "handler": _next_wake_route},
]


registry.on_presence(_restate)
network.on_access_lost(_drop_to)
