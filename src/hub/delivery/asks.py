import json
from typing import Optional, Tuple

from contract.platform import PastorError, log_event, now_ms
from hub import delivery, network, registry
from hub.db import transaction
from hub.delivery import ask_chart as chart
from hub.delivery import threads, wakes
from hub.events import append

DEFAULT_DEADLINE_S = 10 * 60
MAX_DEADLINE_S = 24 * 60 * 60
ASK_SCHEMA = "pastor.ask@1"
FORK_SCHEMA = "pastor.fork_answer@1"
OPEN = tuple(state for state in chart.STATES if state not in chart.FINAL)
COLUMNS = "id, space, repo, asker, asked, state, reason, thread, question, answer, deadline_ms, created_ms"
LATE = {"posted": "{asked}'s daemon did not take the question before its deadline",
        "at_daemon": "{asked}'s daemon took the question but started no answer before its deadline",
        "answering": "the fork of {asked}'s session did not answer before the deadline"}


def view(row) -> dict:
    return {"ask": row["id"], "space": row["space"], "repo": row["repo"], "asker": row["asker"], "asked": row["asked"],
            "state": row["state"], "reason": row["reason"], "thread": row["thread"], "question": row["question"],
            "answer": row["answer"], "deadline_ms": row["deadline_ms"], "created_ms": row["created_ms"]}


def _row(tx, ask: str):
    return tx.execute(f"SELECT {COLUMNS} FROM asks WHERE id = ?", (ask,)).fetchone()


def _no_ask(ask: str) -> PastorError:
    return PastorError("not_found", f"no question {ask} for you", "Use the ask id from pastor_ask or an ask wake.")


def _move(tx, row, event: str, actor: str, reason: Optional[str] = None, answer: Optional[str] = None) -> dict:
    state = chart.next(row["state"], event)
    if state is None:
        raise PastorError("invalid_state", f"question {row['id']} is {row['state']}, and {event.lower()} does not apply",
                          "Drop it: the question was answered, refused or expired.")
    moved = tx.execute("UPDATE asks SET state = ?, reason = coalesce(?, reason), answer = coalesce(?, answer), "
                       "updated_ms = ? WHERE id = ? AND state = ?",
                       (state, reason, answer, now_ms(), row["id"], row["state"])).rowcount
    if not moved:
        raise PastorError("invalid_state", f"question {row['id']} moved while this was decided", "Read it again.")
    after = view(_row(tx, row["id"]))
    if after["thread"]:
        append(tx, space=after["space"], type="ask.updated", actor=actor, data=after, thread=after["thread"])
    log_event("ask.moved", ask=row["id"], was=row["state"], state=state, reason=reason)
    return after


def _expire(tx, row, reason: str, actor: str = network.HUB) -> dict:
    after = _move(tx, row, "EXPIRE", actor, reason=reason)
    text = f"Question {row['id']} from {row['asker']} to {row['asked']} expired: {reason}."
    data = [{"schema": delivery.NOTICE_SCHEMA, "value": {"notice": "ask_expired", "ask": row["id"], "reason": reason}}]
    told = network.refusal(tx, row["space"], [row["asker"]]) is None
    delivery.notice(tx, thread=row["thread"], space=row["space"], recipients=[row["asker"]] if told else [], text=text,
                    data=data, urgency="normal")
    if told:
        delivery.notice(tx, thread=row["thread"], space=row["space"], recipients=[network.owner_of(row["asker"])],
                        text=text, data=data, urgency="low")
    return after


def _fork_of(tx, agent: str) -> str:
    fork = f"{agent} (fork)"
    registry.add_identity(tx, {"agent": fork, "owner": network.owner_of(agent), "name": fork})
    return fork


def _answering(tx, asker: str, to: str, repo: Optional[str]) -> Tuple[str, str]:
    person = "/" not in to
    rows = tx.execute(f"SELECT id, space FROM agents WHERE {'owner' if person else 'id'} = ? AND role IN (?, ?) "
                      "AND revoked_ms IS NULL AND space = coalesce(?, space) "
                      + ("AND role = 'agent' AND json_extract(card, '$.kind') = 'local_harness' " if person else "")
                      + "ORDER BY coalesce(seen_ms, 0) DESC, id", (to, *registry.AGENT_ROLES, repo)).fetchall()
    for row in rows:
        if network.refusal(tx, row["space"], [asker]) is None:
            return row["id"], row["space"]
    where = f" you can ask{f' in {repo}' if repo else ''}"
    raise PastorError("not_found", f"{to} has no agent{where}" if person else f"no agent {to}{where}",
                      "Ask about a repository you can read where they have a session, or message them.")


def _refusal(tx, space: str, asker: str, asked: str) -> Optional[str]:
    kind = registry.card_of(tx, asked).get("kind")
    reason = network.refusal(tx, space, [asker, asked])
    if reason is None and kind != "local_harness":
        reason = f"{asked} has no session on a laptop to fork"
    return reason


def _insert(tx, id: str, space: str, asker: str, asked: str, deadline: int, state: str, reason: Optional[str] = None,
            thread: Optional[str] = None, question: Optional[str] = None):
    now = now_ms()
    tx.execute(f"INSERT INTO asks({COLUMNS}, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
               (id, space, space, asker, asked, state, reason, thread, question, deadline, now, now))
    log_event("ask.moved", ask=id, was=None, state=state, reason=reason)
    return _row(tx, id)


def ask(tx, caller, body: dict) -> dict:
    id = threads.derived_id(tx, "q_", caller.agent, body.get("id") or json.dumps([body["to"], body.get("repo"),
                                                                                   body["question"]]))
    earlier = _row(tx, id)
    while earlier is not None and not body.get("id") and earlier["state"] in chart.FINAL:
        id = threads.derived_id(tx, "q_", caller.agent, id)
        earlier = _row(tx, id)
    if earlier is not None:
        return view(earlier)
    asked, space = _answering(tx, caller.agent, body["to"],
                              registry.normalize_space(body["repo"]) if body.get("repo") else None)
    if asked == caller.agent:
        raise PastorError("invalid_input", "$.to: names the asking agent itself", "Ask another agent or person.")
    deadline = now_ms() + min(body.get("deadline_s") or DEFAULT_DEADLINE_S, MAX_DEADLINE_S) * 1000
    reason = _refusal(tx, space, caller.agent, asked)
    if reason:
        return view(_insert(tx, id, space, caller.agent, asked, deadline, chart.next(chart.INITIAL, "REFUSE"), reason))
    thread = threads.derived_id(tx, "t_", space, id)
    topic = f"Question for {asked} about {space}"
    root = threads.call(tx, "post", channel=registry.channel(tx, space), text=topic,
                        profile=registry.board_profile(tx, caller.agent), **threads.own_post(tx, thread))
    threads.index_thread(tx, space=space, app="chat", topic=topic, opened_by=caller.agent, board_root=root["id"],
                         id=thread)
    question = delivery.compose(tx, id=threads.derived_id(tx, "m_", id), space=space, thread=thread,
                                sender=caller.agent, to=[{"kind": "agent", "id": asked}], act="ask",
                                text=body["question"], urgency="normal",
                                data=[{"schema": ASK_SCHEMA, "value": {"ask": id, "repo": space}}],
                                reply_by_ms=deadline, ttl_ms=deadline, in_reply_to=None)
    delivery.post(tx, question, [])
    row = _insert(tx, id, space, caller.agent, asked, deadline, chart.INITIAL, thread=thread, question=question["id"])
    append(tx, space=space, type="ask.updated", actor=caller.agent, data=view(row), thread=thread)
    if registry.shown_of(tx, asked) == registry.LIMITED:
        return _expire(tx, row, f"{network.owner_of(asked)} is out of usage, so {asked} cannot answer now")
    wakes.queue(tx, agent=asked, space=space, thread=thread, reason=wakes.ASK, ask=id, deadline_ms=deadline)
    return view(row)


def _taken(tx, wake: Optional[dict]) -> Optional[dict]:
    if wake is None or wake["reason"] != wakes.ASK:
        return wake
    row = _row(tx, wake["ask"])
    if row["state"] in chart.FINAL:
        raise PastorError("invalid_state", f"question {row['id']} is {row['state']}", "Drop the wake.")
    if row["state"] == chart.INITIAL:
        _move(tx, row, "HAND_OVER", wake["agent"])
        row = _row(tx, wake["ask"])
    if wake["state"] == wakes.CLAIMED:
        _move(tx, row, "START_ANSWER", wake["agent"])
    return wake


def _mine(tx, caller, ask: str, *roles: str):
    row = _row(tx, ask)
    if row is None or caller.agent not in [row[role] for role in roles]:
        raise _no_ask(ask)
    return row


def answer(tx, caller, ask: str, text: str) -> dict:
    row = _mine(tx, caller, ask, "asked")
    if row["state"] != "answering":
        raise PastorError("invalid_state", f"question {ask} is {row['state']}, not answering",
                          "Claim its wake first; an answer is posted once.")
    message = delivery.compose(tx, id=threads.derived_id(tx, "m_", ask, "answer"), space=row["space"],
                               thread=row["thread"], sender=_fork_of(tx, row["asked"]),
                               to=[{"kind": "agent", "id": row["asker"]}],
                               act="answer", text=f"[fork answer] {text}", urgency="normal",
                               data=[{"schema": FORK_SCHEMA, "value": {"ask": ask, "agent": row["asked"]}}],
                               reply_by_ms=None, ttl_ms=None, in_reply_to=row["question"])
    delivery.post(tx, message, [row["asker"]])
    return _move(tx, row, "POST_ANSWER", caller.agent, answer=message["id"])


def fail(tx, caller, ask: str, reason: str) -> dict:
    row = _mine(tx, caller, ask, "asked")
    if row["state"] not in OPEN:
        raise PastorError("invalid_state", f"question {ask} is {row['state']}", "Nothing more can happen to it.")
    return _expire(tx, row, reason, caller.agent)


def expire_due(tx, now: int) -> None:
    for row in tx.execute(f"SELECT {COLUMNS} FROM asks WHERE state IN ({', '.join('?' * len(OPEN))}) "
                          "AND deadline_ms <= ?", (*OPEN, now)).fetchall():
        _expire(tx, row, LATE[row["state"]].format(asked=row["asked"]))


def _show(tx, caller, ask: str) -> dict:
    row = _mine(tx, caller, ask, "asker", "asked")
    reason = network.refusal(tx, row["space"], [caller.agent])
    if reason:
        raise PastorError("forbidden", f"question {ask} is closed to you: {reason}", "Ask an owner to fix access.")
    found = tx.execute("SELECT body FROM messages WHERE id = ?", (row["question"],)).fetchone() if row["question"] else None
    return {**view(row), "text": json.loads(found["body"])["text"] if found else None}


def _access_lost(tx, login: str) -> None:
    for row in tx.execute(f"SELECT {COLUMNS} FROM asks WHERE state IN ({', '.join('?' * len(OPEN))})", OPEN).fetchall():
        reason = network.refusal(tx, row["space"], [row["asker"], row["asked"]])
        if reason and login in (network.owner_of(row["asker"]), network.owner_of(row["asked"])):
            _expire(tx, row, f"not answered: {reason}")


network.on_access_lost(_access_lost)


def _ask_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return ask(tx, ctx.caller, body)


def _show_route(ctx, _body) -> dict:
    with transaction(ctx.db, write=False) as tx:
        return _show(tx, ctx.caller, ctx.query["id"])


def _answer_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return answer(tx, ctx.caller, ctx.query["id"], body["text"])


def _take_route(take):
    def handler(ctx, _body: dict) -> Optional[dict]:
        with transaction(ctx.db) as tx:
            return _taken(tx, take(tx, ctx.caller, ctx.query["id"]))
    return handler


def _fail_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return fail(tx, ctx.caller, ctx.query["id"], body["reason"])


ROUTES = [
    {"method": "POST", "path": "/v1/ask", "scope": network.SPACE, "roles": ("agent", "hosted"),
     "schema": "ask_request@1", "handler": _ask_route},
    {"method": "GET", "path": "/v1/asks/{id}", "scope": network.SPACE, "roles": ("agent", "hosted"),
     "handler": _show_route},
    {"method": "POST", "path": "/v1/asks/{id}/answer", "scope": network.SPACE, "roles": ("agent",),
     "schema": "ask_answer@1", "handler": _answer_route},
    {"method": "POST", "path": "/v1/asks/{id}/fail", "scope": network.SPACE, "roles": ("agent",),
     "schema": "ask_fail@1", "handler": _fail_route},
    {"method": "POST", "path": "/v1/wakes/{id}/ack", "scope": "own", "roles": ("agent", "hosted"),
     "schema": "wake_take@1", "handler": _take_route(wakes.ack)},
    {"method": "POST", "path": "/v1/wakes/{id}/claim", "scope": "own", "roles": ("agent", "hosted"),
     "schema": "wake_take@1", "handler": _take_route(wakes.claim)},
]
