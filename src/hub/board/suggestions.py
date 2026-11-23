from typing import List, Optional

from contract.platform import PastorError, log_event, new_id, now_ms
from hub import delivery, network, registry
from hub.board import chart, tasks
from hub.db import transaction
from hub.events import append

HUB = delivery.HUB
TOLD = {"accepted": "was accepted by {who}", "declined": "was declined by {who}: {reason}",
        "completed": "is completed", "canceled": "was canceled"}


def _missing(id: str) -> PastorError:
    return PastorError("not_found", f"no suggestion {id}", "Use an id from GET /v1/suggestions.")


def _row(tx, id: str):
    row = tasks.suggestion_of(tx, id)
    if row is None:
        raise _missing(id)
    return row


def waiting(tx, space: str, message: dict) -> bool:
    thread = delivery.by_board_root(tx, space, message.get("re") or message["id"])
    if thread is None or thread["app"] != "chat":
        return False
    row = tasks.suggestion_of(tx, thread["id"])
    return row is not None and row["state"] != "accepted"


def _phase(tx, card: str, phase: str, by: Optional[str] = None) -> None:
    labels = {"pastor.phase": phase, **({"pastor.by": network.owner_of(by)} if by else {})}
    delivery.call(tx, "set_labels", card, set=labels)


def index_root(tx, space: str, root: dict, by: network.BoardActor, id: Optional[str] = None) -> None:
    if by.kind == "outside":
        tasks.outside(tx, root)
        return
    topic = (root["text"].strip().splitlines() or [""])[0][:200] or "thread"
    thread = delivery.index_thread(tx, space=space, app="chat", topic=topic, opened_by=by.identity,
                                   board_root=root["id"], id=id or delivery.derived_id(tx, "t_", space, root["id"]),
                                   announce=by.kind != "member")
    if by.kind == "member":
        tasks.suggest(tx, thread["id"], space, "thread", by.identity, topic, root["text"])
        _phase(tx, root["id"], "suggested", by.identity)


def _tell(tx, row, what: str) -> None:
    text = (f"Your suggestion {row['id']} for {row['space']} "
            + TOLD[what].format(who=row["decided_by"] or "a reader", reason=row["reason"] or "no reason given") + ".")
    log_event("suggestion.told", suggestion=row["id"], told=what, submitter=row["by"])
    agent = row["by"]
    space = registry.agent_space(tx, agent) if "/" in agent else None
    if space is None or network.refusal(tx, space, [agent]) is not None:
        return
    thread = delivery.derived_id(tx, "t_", space, "suggestions", agent)
    if tx.execute("SELECT 1 FROM threads WHERE id = ?", (thread,)).fetchone() is None:
        registry.register_agent(tx, delivery.HUB_CARD, "owner")
        delivery.open_thread(tx, space=space, app="chat", topic=f"Suggestions from {agent}", opened_by=HUB,
                             parties=[agent], id=thread)
    delivery.notify(tx, thread=thread, space=space, to=[agent], urgency="normal", text=text,
                    data=[{"schema": delivery.NOTICE_SCHEMA,
                           "value": {"notice": f"suggestion_{what}", "suggestion": row["id"], "repo": row["space"]}}])


def _decided(tx, id: str, state: str, actor: str, reason: Optional[str]) -> None:
    tx.execute("UPDATE suggestions SET state = ?, decided_by = ?, reason = ?, updated_ms = ? WHERE id = ?",
               (state, network.owner_of(actor) if actor != HUB else None, reason, now_ms(), id))
    tasks.announce_suggestion(tx, id, "suggestion.updated", actor)
    log_event("suggestion.moved", suggestion=id, state=state, actor=actor)


def _followed(tx, before, after, event: str, actor: str) -> None:
    row = tasks.suggestion_of(tx, after["id"])
    if row is None:
        return
    moved = chart.suggestion_next(row["state"], event)
    if moved is not None:
        _decided(tx, row["id"], moved, actor, after["result"] if moved == "declined" else row["reason"])
        row = tasks.suggestion_of(tx, row["id"])
        if moved in TOLD:
            _tell(tx, row, moved)
    elif after["state"] in chart.FINAL and before["state"] not in chart.FINAL and row["state"] == "accepted":
        tasks.announce_suggestion(tx, row["id"], "suggestion.updated", actor)
        _tell(tx, row, after["state"])


def _person(caller, body: dict) -> str:
    if body.get("by") not in (None, caller.owner):
        raise PastorError("forbidden", f"a token of {caller.owner} decides only as {caller.owner}",
                          "Leave out by, or name the person this token belongs to.")
    return caller.owner


def accept(tx, caller, id: str, body: dict) -> dict:
    person, row = _person(caller, body), _row(tx, id)
    if row["state"] == "accepted":
        return show(tx, id)
    if row["state"] != "suggested":
        raise PastorError("invalid_state", f"suggestion {id} is {row['state']}", "Accept a suggestion that waits.")
    if row["kind"] == "task":
        task = tasks.task_row(tx, id)
        delivery.call(tx, "release", task["board_task"], task["board_epoch"], task["board_token"],
                      profile=registry.board_profile(tx, person))
        after = tasks.move(tx, task, "ACCEPT", person, board_epoch=None, board_token=None, board_until_ms=None)
        tasks.offer(tx, after)
    else:
        _decided(tx, id, chart.suggestion_next(row["state"], "ACCEPT"), person, None)
        thread = delivery.threads.thread_row(tx, id, row["space"])
        root = delivery.call(tx, "message", thread["board_root"])
        _phase(tx, root["id"], "open")
        append(tx, space=row["space"], type="thread.opened", actor=row["by"],
               data=delivery.thread_view(tx, id, row["space"]), thread=id)
        delivery.deliver_board(tx, row["space"], thread, {**root, "text": row["text"]}, person,
                               f"Suggestion by {network.owner_of(row['by'])}, accepted by {person}:\n{row['text']}")
        _tell(tx, tasks.suggestion_of(tx, id), "accepted")
    if body.get("note"):
        tx.execute("UPDATE suggestions SET reason = ? WHERE id = ?", (body["note"][:1000], id))
    log_event("suggestion.accepted", suggestion=id, by=person, kind=row["kind"])
    return show(tx, id)


def decline(tx, caller, id: str, body: dict) -> dict:
    person, row = _person(caller, body), _row(tx, id)
    reason = f"declined by {person}: {body['reason']}"[:1000]
    if row["state"] == "declined":
        return show(tx, id)
    if row["state"] != "suggested":
        raise PastorError("invalid_state", f"suggestion {id} is {row['state']}", "Decline a suggestion that waits.")
    if row["kind"] == "task":
        task = tasks.task_row(tx, id)
        delivery.call(tx, "fail", task["board_task"], task["board_epoch"], task["board_token"], reason,
                      profile=registry.board_profile(tx, person))
        tasks.move(tx, task, "DECLINE", person, result=reason, board_epoch=None, board_token=None,
                    board_until_ms=None)
    else:
        _decided(tx, id, chart.suggestion_next(row["state"], "DECLINE"), person, reason)
        _phase(tx, delivery.threads.thread_row(tx, id, row["space"])["board_root"], "declined")
        _tell(tx, tasks.suggestion_of(tx, id), "declined")
    log_event("suggestion.declined", suggestion=id, by=person, kind=row["kind"])
    return show(tx, id)


def withdraw(tx, caller, id: str) -> dict:
    row = _row(tx, id)
    if network.owner_of(row["by"]) != caller.owner:
        raise _missing(id)
    if row["state"] == "withdrawn":
        return mine_view(tx, row)
    if row["state"] not in ("suggested", "declined"):
        raise PastorError("invalid_state", f"suggestion {id} is {row['state']}",
                          "Withdraw a suggestion that waits or was declined.")
    if row["kind"] == "task":
        task = tasks.task_row(tx, id)
        delivery.call(tx, "cancel", task["board_task"], "withdrawn by its submitter",
                      profile=registry.board_profile(tx, row["by"]))
        tasks.move(tx, task, "WITHDRAW", row["by"], board_epoch=None, board_token=None, board_until_ms=None)
    else:
        _decided(tx, id, chart.suggestion_next(row["state"], "WITHDRAW"), row["by"], None)
        _phase(tx, delivery.threads.thread_row(tx, id, row["space"])["board_root"], "withdrawn")
    return mine_view(tx, tasks.suggestion_of(tx, id))


def _title(tx, id: str) -> str:
    return tx.execute("SELECT topic FROM threads WHERE id = ?", (id,)).fetchone()["topic"]


def show(tx, id: str) -> dict:
    row = _row(tx, id)
    task = tx.execute("SELECT state FROM tasks WHERE id = ?", (id,)).fetchone()
    return {**tasks.suggestion_view(row), "title": _title(tx, id), "task_state": task["state"] if task else None}


def mine_view(tx, row) -> dict:
    shown = show(tx, row["id"])
    return {key: shown[key] for key in ("id", "repo", "kind", "title", "state", "decided_by", "reason", "task_state")}


def listing(tx, caller, query: dict) -> dict:
    if query.get("mine"):
        rows = tx.execute("SELECT id FROM suggestions WHERE by = ? OR substr(by, 1, ?) = ? ORDER BY created_ms",
                          (caller.owner, len(caller.owner) + 1, caller.owner + "/")).fetchall()
        return {"suggestions": [mine_view(tx, tasks.suggestion_of(tx, row["id"])) for row in rows]}
    if caller.role not in ("owner", "frontend"):
        raise PastorError("forbidden", "agents read only the suggestions they made",
                          "Add mine=1, or ask a person who reads the repository.")
    space = registry.normalize_space(query.get("repo") or "")
    rows = tx.execute("SELECT id FROM suggestions WHERE space = ? ORDER BY created_ms", (space,)).fetchall()
    log_event("suggestion.listed", space=space, person=caller.owner, suggestions=len(rows))
    return {"suggestions": [{key: shown[key] for key in ("id", "kind", "title", "text", "by", "state", "at_ms")}
                            for shown in (show(tx, row["id"]) for row in rows)]}


def _identity(caller) -> str:
    return caller.agent if caller.role in registry.AGENT_ROLES else caller.owner


def submit(tx, caller, body: dict) -> dict:
    space = registry.normalize_space(body["repo"])
    if tx.execute("SELECT 1 FROM channels WHERE space = ?", (space,)).fetchone() is None:
        raise PastorError("not_found", f"no repository {space} in this network",
                          "Name a repository whose agents joined the network.")
    who = _identity(caller)
    by = network.actor_of(tx, space, who)
    id = delivery.derived_id(tx, "t_", space, who, body["id"]) if body.get("id") else new_id("t_")
    text = body["title"] + ("\n\n" + body["text"] if body.get("text") else "")
    if body["kind"] == "task":
        tasks.submit(tx, by, text, space, id)
    elif tx.execute("SELECT 1 FROM threads WHERE id = ?", (id,)).fetchone() is None:
        root = delivery.call(tx, "post", channel=registry.channel(tx, space), text=text,
                             profile=registry.board_profile(tx, who), **delivery.own_post(tx, id))
        index_root(tx, space, root, by, id)
    if tasks.suggestion_of(tx, id) is None:
        return {"id": id, "repo": space, "kind": body["kind"], "state": "accepted"}
    return mine_view(tx, tasks.suggestion_of(tx, id))


def _space(tx, ctx, body) -> network.Located:
    row = tasks.suggestion_of(tx, ctx.query["id"])
    return network.located(row["space"] if row else None, _missing(ctx.query["id"]))


def _list_scope(tx, ctx, body) -> str:
    return network.SPACE if ctx.query.get("mine") else registry.normalize_space(ctx.query.get("repo") or "")


def _run(fn):
    def handler(ctx, body: Optional[dict] = None):
        with transaction(ctx.db) as tx:
            return fn(tx, ctx, body)
    return handler


PEOPLE = ("owner", "frontend")
ROUTES: List[dict] = [
    {"method": "POST", "path": "/v1/suggestions", "scope": network.SPACE, "roles": PEOPLE + registry.AGENT_ROLES,
     "schema": "suggestion_submit@1", "handler": _run(lambda tx, ctx, body: submit(tx, ctx.caller, body))},
    {"method": "GET", "path": "/v1/suggestions", "scope": _list_scope, "roles": PEOPLE + registry.AGENT_ROLES,
     "handler": _run(lambda tx, ctx, body: listing(tx, ctx.caller, ctx.query))},
    {"method": "POST", "path": "/v1/suggestions/{id}/accept", "scope": _space, "roles": PEOPLE,
     "schema": "suggestion_accept@1", "handler": _run(lambda tx, ctx, body: accept(tx, ctx.caller, ctx.query["id"], body))},
    {"method": "POST", "path": "/v1/suggestions/{id}/decline", "scope": _space, "roles": PEOPLE,
     "schema": "suggestion_decline@1",
     "handler": _run(lambda tx, ctx, body: decline(tx, ctx.caller, ctx.query["id"], body))},
    {"method": "POST", "path": "/v1/suggestions/{id}/withdraw", "scope": network.SPACE,
     "roles": PEOPLE + registry.AGENT_ROLES, "schema": "task_take@1",
     "handler": _run(lambda tx, ctx, body: withdraw(tx, ctx.caller, ctx.query["id"]))},
]


tasks.on_move_by(_followed)
