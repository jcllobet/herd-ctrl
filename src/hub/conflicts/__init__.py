import json
import os
from typing import Dict, List, Optional

from contract import regions
from contract.platform import PastorError, log_event, new_id, now_ms
from hub import decisions, delivery, network, registry
from hub.board import tasks
from hub.conflicts import chart
from hub.db import transaction
from hub.events import append

COORD_SCHEMA = "pastor.coordination@1"
DECISION_SCHEMA = "pastor.decision@1"
COLUMNS = (
    "id, space, task, file, region, holder_task, holder_agent, requester_task, requester_agent, "
    "parties, phase, outcome, decider, owner_call, summary, rounds, max_rounds, argued, plans, "
    "humans_asked, same_task, resolutions, debate_deadline_ms, owners_asked_ms, announced, opened_ms, updated_ms"
)


def _env_int(name: str, default: int) -> int:
    text = os.environ.get(name, "").strip()
    return int(text) if text else default


def _env_ms(name: str, default_s: int) -> int:
    text = os.environ.get(name, "").strip()
    return int(float(text) * 1000) if text else default_s * 1000


def pareto_enabled() -> bool:
    return os.environ.get("PASTOR_PARETO_ENABLED", "").strip().lower() in ("1", "true", "on", "yes")


def max_rounds() -> int:
    return max(1, _env_int("PASTOR_LADDER_ROUNDS", 3))


def debate_deadline_ms() -> int:
    return _env_ms("PASTOR_LADDER_DEADLINE_S", 600)


def owner_silence_ms() -> int:
    return _env_ms("PASTOR_LADDER_OWNER_SILENCE_S", 86400)


def _view(row) -> dict:
    return {
        "id": row["id"],
        "space": row["space"],
        "task": row["task"],
        "file": row["file"],
        "region": row["region"],
        "holder_task": row["holder_task"],
        "holder_agent": row["holder_agent"],
        "requester_task": row["requester_task"],
        "requester_agent": row["requester_agent"],
        "parties": json.loads(row["parties"]),
        "phase": row["phase"],
        "outcome": row["outcome"],
        "decider": row["decider"],
        "owner_call": row["owner_call"],
        "summary": row["summary"],
        "rounds": row["rounds"],
        "max_rounds": row["max_rounds"],
        "argued": json.loads(row["argued"]),
        "plans": json.loads(row["plans"]),
        "humans_asked": bool(row["humans_asked"]),
        "same_task": bool(row["same_task"]),
        "resolutions": row["resolutions"],
        "debate_deadline_ms": row["debate_deadline_ms"],
        "owners_asked_ms": row["owners_asked_ms"],
        "opened_ms": row["opened_ms"],
        "updated_ms": row["updated_ms"],
    }


def _row(tx, cid: str):
    return tx.execute(f"SELECT {COLUMNS} FROM coordinations WHERE id = ?", (cid,)).fetchone()


def _no_coord(cid: str) -> PastorError:
    return PastorError("not_found", f"no coordination {cid}", "Use a coordination id from GET /v1/coordinations.")


def _owners(tx, parties: List[str]) -> List[str]:
    found: List[str] = []
    for agent in parties:
        owner = network.owner_of(agent)
        if owner and owner not in found and network.member_of(tx, owner):
            found.append(owner)
    return found


def _post_card(tx, row, schema: str, to: List[str], text: str) -> None:
    if not to:
        return
    try:
        delivery.notify(
            tx,
            thread=row["task"],
            space=row["space"],
            to=to,
            urgency="normal",
            text=text,
            data=[{"schema": schema, "value": _view(row)}],
        )
    except PastorError:
        pass


def _sync_task_label(tx, task_id: str) -> None:
    row = tx.execute(f"SELECT {tasks.COLUMNS} FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is not None and row["board_task"]:
        try:
            tasks._labels(tx, row)
        except PastorError:
            pass


def _move(tx, row, event: str, actor: str, *, event_type: str, **changes):
    if row["phase"] in chart.FINAL or row["resolutions"] >= 1:
        raise PastorError("invalid_state", f"coordination {row['id']} is already settled",
                          "A settled coordination cannot move again.")
    to = chart.next(row["phase"], event)
    if to is None:
        raise PastorError("invalid_state", f"coordination {row['id']} in {row['phase']} cannot take {event.lower()}",
                          "Read the coordination state first.")
    if to == "pareto" and not pareto_enabled():
        raise PastorError("invalid_state", "Pareto is turned off", "Escalation goes to the owners while Pareto is off.")
    now = now_ms()
    sets = {"phase": to, "updated_ms": now, **changes}
    if to == "settled":
        sets["resolutions"] = row["resolutions"] + 1
    tx.execute(
        f"UPDATE coordinations SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ? AND phase = ?",
        (*sets.values(), row["id"], row["phase"]),
    )
    after = _row(tx, row["id"])
    append(tx, space=after["space"], type=event_type, actor=actor, thread=after["task"], data=_view(after))
    log_event(event_type, coordination=after["id"], task=after["task"], phase=after["phase"], outcome=after["outcome"])
    if to == "settled":
        _sync_task_label(tx, after["task"])
    return after


def open_from_denial(
    tx,
    *,
    space: str,
    holder_task: str,
    holder_agent: str,
    requester_task: str,
    requester_agent: str,
    file: str,
    region: str,
    note: str = "",
) -> dict:
    existing = tx.execute(
        f"SELECT {COLUMNS} FROM coordinations WHERE space = ? AND task = ? AND file = ? AND phase != 'settled' "
        "ORDER BY opened_ms, id",
        (space, holder_task, file),
    ).fetchall()
    for row in existing:
        if regions.overlaps(row["region"], region):
            parties = json.loads(row["parties"])
            if requester_agent not in parties:
                parties.append(requester_agent)
                now = now_ms()
                tx.execute(
                    "UPDATE coordinations SET parties = ?, announced = 0, updated_ms = ? WHERE id = ?",
                    (json.dumps(parties), now, row["id"]),
                )
                row = _row(tx, row["id"])
                append(tx, space=space, type="coord.joined", actor=requester_agent, thread=row["task"], data=_view(row))
                log_event("coord.joined", coordination=row["id"], task=row["task"], agent=requester_agent)
            return _view(row)

    cid = new_id("c_")
    now = now_ms()
    same = int(requester_task == holder_task)
    parties = list(dict.fromkeys([holder_agent, requester_agent]))
    tx.execute(
        f"INSERT INTO coordinations({COLUMNS}) VALUES ({', '.join('?' * 27)})",
        (
            cid, space, holder_task, file, region, holder_task, holder_agent, requester_task, requester_agent,
            json.dumps(parties), chart.INITIAL, None, "none", None, None, 0, max_rounds(), "[]", "{}",
            0, same, 0, None, None, 0, now, now,
        ),
    )
    row = _row(tx, cid)
    append(tx, space=space, type="intent.overlap", actor=requester_agent, thread=holder_task, data=_view(row))
    append(tx, space=space, type="coord.opened", actor="hub", thread=holder_task, data=_view(row))
    log_event("coord.opened", coordination=cid, task=holder_task, file=file, region=region, same_task=bool(same))
    if same:
        row = _move(
            tx,
            row,
            "SAME_TASK",
            holder_agent,
            event_type="ladder.settled",
            outcome="owner_call",
            decider=holder_agent,
            summary=note or f"Same-task overlap on {regions.label(file, region)}: controller {holder_agent} decides.",
        )
        return _view(row)
    return _view(row)


def _escalate_debate(tx, row, actor: str) -> dict:
    if pareto_enabled():
        after = _move(tx, row, "DEADLINE_PARETO", actor, event_type="ladder.pareto", decider="judge")
        _post_card(
            tx,
            after,
            DECISION_SCHEMA,
            json.loads(after["parties"]),
            f"Debate on {regions.label(after['file'], after['region'])} reached its limit; "
            "Pareto judge is enabled and will score the candidates.",
        )
        return _view(after)
    now = now_ms()
    after = _move(
        tx,
        row,
        "DEADLINE_OWNERS",
        actor,
        event_type="ladder.owners_asked",
        decider="owners",
        humans_asked=1,
        owners_asked_ms=now,
    )
    owners = _owners(tx, json.loads(after["parties"]))
    _post_card(
        tx,
        after,
        DECISION_SCHEMA,
        owners,
        f"Agents could not settle the clash on {regions.label(after['file'], after['region'])} in task {after['task']} "
        f"after {after['rounds']} debate rounds. Override with POST /v1/decisions/{after['id']}/override, "
        f"or silence for 24 h leaves {after['holder_agent']}'s call standing.",
    )
    return _view(after)


def act(tx, caller, cid: str, action: str, text: str = "") -> dict:
    row = _row(tx, cid)
    if row is None:
        raise _no_coord(cid)
    parties = json.loads(row["parties"])
    if caller.agent not in parties and action != "judge_pick":
        raise PastorError("forbidden", f"{caller.agent} is not a party to coordination {cid}",
                          "Only participating agents act in a coordination.")
    if row["phase"] in chart.FINAL:
        raise PastorError("invalid_state", f"coordination {cid} is already settled",
                          "A settled coordination takes no more actions.")

    if action == "plan":
        if row["phase"] != "plans":
            raise PastorError("invalid_state", f"coordination {cid} is in {row['phase']}, not plans")
        plans = json.loads(row["plans"])
        plans[caller.agent] = text
        now = now_ms()
        tx.execute("UPDATE coordinations SET plans = ?, updated_ms = ? WHERE id = ?", (json.dumps(plans), now, cid))
        after = _row(tx, cid)
        append(tx, space=after["space"], type="coord.plans", actor=caller.agent, thread=after["task"],
               data={**_view(after), "plan_by": caller.agent, "plan": text})
        return _view(after)

    if action == "apart":
        after = _move(tx, row, "APART", caller.agent, event_type="coord.apart", outcome="apart",
                      decider=caller.agent, summary=text or "Different regions; proceed apart.")
        _post_card(tx, after, COORD_SCHEMA, parties,
                   f"Settled apart on {regions.label(after['file'], after['region'])}: {after['summary']}")
        return _view(after)

    if action == "shape":
        after = _move(tx, row, "SHAPE", caller.agent, event_type="coord.shape", outcome="shared_shape",
                      decider="both", summary=text or "Agreed shared shape.")
        _post_card(tx, after, COORD_SCHEMA, parties,
                   f"Agreed shared shape on {regions.label(after['file'], after['region'])}: {after['summary']}")
        return _view(after)

    if action == "clash":
        after = _move(tx, row, "CLASH", caller.agent, event_type="coord.clash", decider=row["holder_agent"])
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"Plans clash on {regions.label(after['file'], after['region'])}. "
                   f"Task owner {after['holder_agent']} decides first.")
        return _view(after)

    if action == "owner_call":
        if row["phase"] != "owner_decides":
            raise PastorError("invalid_state", f"owner_call is only valid in owner_decides, not {row['phase']}")
        if caller.agent != row["holder_agent"]:
            raise PastorError("forbidden", f"only task holder {row['holder_agent']} makes the owner call",
                              "Wait for the holder's call, then accept or contest it.")
        now = now_ms()
        tx.execute("UPDATE coordinations SET owner_call = ?, updated_ms = ? WHERE id = ?", (text, now, cid))
        after = _row(tx, cid)
        append(tx, space=after["space"], type="ladder.owner_call", actor=caller.agent, thread=after["task"],
               data=_view(after))
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"Owner call by {caller.agent} on {regions.label(after['file'], after['region'])}: {text}")
        return _view(after)

    if action == "accept":
        if row["phase"] != "owner_decides":
            raise PastorError("invalid_state", f"accept is only valid in owner_decides, not {row['phase']}")
        if caller.agent == row["holder_agent"]:
            raise PastorError("forbidden", "the non-holder party accepts or contests the owner call")
        after = _move(tx, row, "ACCEPT", caller.agent, event_type="ladder.settled", outcome="owner_call",
                      decider=row["holder_agent"], summary=text or row["owner_call"] or "Owner's call accepted.")
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"Settled: {after['holder_agent']}'s call stands ({after['summary']}).")
        return _view(after)

    if action == "contest":
        if row["phase"] != "owner_decides":
            raise PastorError("invalid_state", f"contest is only valid in owner_decides, not {row['phase']}")
        if caller.agent == row["holder_agent"]:
            raise PastorError("forbidden", "the holder cannot contest its own call")
        now = now_ms()
        after = _move(
            tx,
            row,
            "CONTEST",
            caller.agent,
            event_type="ladder.debate",
            decider="both",
            rounds=0,
            argued="[]",
            debate_deadline_ms=now + debate_deadline_ms(),
        )
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"{caller.agent} contested the owner call ({text or 'objection'}). "
                   f"Debate open: up to {after['max_rounds']} rounds.")
        return _view(after)

    if action == "argue":
        if row["phase"] != "debate":
            raise PastorError("invalid_state", f"argue is only valid in debate, not {row['phase']}")
        argued = json.loads(row["argued"])
        if caller.agent in argued:
            raise PastorError("invalid_state", f"{caller.agent} already argued in round {row['rounds'] + 1}",
                              "Wait for the other party to reply in this round.")
        argued.append(caller.agent)
        rounds = row["rounds"]
        if set(argued) >= set(parties):
            rounds += 1
            argued = []
        now = now_ms()
        tx.execute(
            "UPDATE coordinations SET rounds = ?, argued = ?, updated_ms = ? WHERE id = ?",
            (rounds, json.dumps(argued), now, cid),
        )
        after = _row(tx, cid)
        append(tx, space=after["space"], type="ladder.reply", actor=caller.agent, thread=after["task"],
               data={**_view(after), "text": text})
        if after["rounds"] >= after["max_rounds"]:
            return _escalate_debate(tx, after, "hub")
        return _view(after)

    if action == "agree":
        if row["phase"] != "debate":
            raise PastorError("invalid_state", f"agree is only valid in debate, not {row['phase']}")
        after = _move(tx, row, "AGREE", caller.agent, event_type="ladder.settled", outcome="debate_agreed",
                      decider="both", summary=text or "Debate agreement reached.")
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"Debate settled on {regions.label(after['file'], after['region'])}: {after['summary']}")
        return _view(after)

    if action == "judge_pick":
        if not pareto_enabled() or row["phase"] != "pareto":
            raise PastorError("invalid_state", "judge_pick is only valid in pareto phase with Pareto enabled")
        after = _move(tx, row, "JUDGE_PICK", caller.agent, event_type="ladder.settled", outcome="pareto_picked",
                      decider="judge", summary=text or "Pareto judge picked the leader.")
        _post_card(tx, after, DECISION_SCHEMA, parties,
                   f"Pareto judge picked on {regions.label(after['file'], after['region'])}: {after['summary']}")
        return _view(after)

    raise PastorError("invalid_input", f"unknown coordination act {action!r}")


def override(tx, caller, did: str, choice: str, reason: str = "") -> dict:
    row = _row(tx, did)
    if row is None:
        # Fallback to v1 decisions table if id is a d_... decision.
        dec = tx.execute("SELECT t.space FROM decisions d JOIN threads t ON t.id = d.thread WHERE d.id = ?",
                         (did,)).fetchone()
        if dec is not None:
            return decisions.owner_choice(tx, owner=caller.owner, decision=did, space=dec["space"],
                                          choice=choice, value=None)
        raise _no_coord(did)
    parties = json.loads(row["parties"])
    owners = _owners(tx, parties)
    if caller.owner not in owners:
        raise PastorError("forbidden", f"{caller.owner} is not an owner of any party in {did}",
                          "Only an owner of one of the participating agents may override.")
    event = "OWNERS_DECIDE" if row["phase"] == "owners_asked" else "OVERRIDE"
    summary = f"{choice}" + (f" ({reason})" if reason else "")
    after = _move(
        tx,
        row,
        event,
        caller.owner,
        event_type="ladder.settled",
        outcome="owners_decided",
        decider=caller.owner,
        summary=summary,
    )
    append(tx, space=after["space"], type="decision.override", actor=caller.owner, thread=after["task"],
           data={**_view(after), "choice": choice, "reason": reason})
    _post_card(tx, after, DECISION_SCHEMA, parties,
               f"Owner {caller.owner} decided on {regions.label(after['file'], after['region'])}: {summary}")
    return _view(after)


def tick(db) -> None:
    now = now_ms()
    silence = owner_silence_ms()
    with transaction(db) as tx:
        unannounced = tx.execute(
            f"SELECT {COLUMNS} FROM coordinations WHERE announced = 0 ORDER BY opened_ms, id"
        ).fetchall()
        for row in unannounced:
            parties = json.loads(row["parties"])
            if row["phase"] != "settled":
                _sync_task_label(tx, row["task"])
                _post_card(
                    tx,
                    row,
                    COORD_SCHEMA,
                    parties,
                    f"Overlap on {regions.label(row['file'], row['region'])} in task {row['task']}: "
                    f"{row['holder_agent']} holds it; parties {', '.join(parties)}. Share plans to proceed apart, "
                    f"agree a shared shape, or escalate to the conflict ladder.",
                )
            elif row["same_task"]:
                _post_card(
                    tx,
                    row,
                    DECISION_SCHEMA,
                    parties,
                    f"Same-task overlap on {regions.label(row['file'], row['region'])} in task {row['task']}: "
                    f"controller {row['holder_agent']} decides without debate.",
                )
            tx.execute("UPDATE coordinations SET announced = 1 WHERE id = ?", (row["id"],))
        due_debates = tx.execute(
            f"SELECT {COLUMNS} FROM coordinations WHERE phase = 'debate' AND debate_deadline_ms IS NOT NULL "
            "AND debate_deadline_ms <= ? ORDER BY debate_deadline_ms, id",
            (now,),
        ).fetchall()
        for row in due_debates:
            _escalate_debate(tx, row, "hub")
        due_silent = tx.execute(
            f"SELECT {COLUMNS} FROM coordinations WHERE phase = 'owners_asked' AND owners_asked_ms IS NOT NULL "
            "AND owners_asked_ms <= ? ORDER BY owners_asked_ms, id",
            (now - silence,),
        ).fetchall()
        for row in due_silent:
            after = _move(
                tx,
                row,
                "SILENT_24H",
                "hub",
                event_type="ladder.settled",
                outcome="owner_call_silent",
                decider=row["holder_agent"],
                summary=row["owner_call"] or f"Owners silent for 24 h; {row['holder_agent']}'s call stands.",
            )
            _post_card(tx, after, DECISION_SCHEMA, json.loads(after["parties"]),
                       f"Owners were silent for 24 h; {after['holder_agent']}'s call stands on "
                       f"{regions.label(after['file'], after['region'])}.")


def active_for_task(tx, task_id: str) -> Optional[str]:
    row = tx.execute(
        "SELECT id FROM coordinations WHERE task = ? AND phase != 'settled' ORDER BY opened_ms DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return row["id"] if row else None


def _coord_space(tx, ctx, _body) -> network.Located:
    row = _row(tx, ctx.query["id"])
    return network.located(row["space"] if row else None, _no_coord(ctx.query["id"]))


def _override_space(tx, ctx, _body) -> network.Located:
    did = ctx.query["id"]
    row = _row(tx, did)
    if row is not None:
        return network.located(row["space"], _no_coord(did))
    dec = tx.execute("SELECT t.space FROM decisions d JOIN threads t ON t.id = d.thread WHERE d.id = ?",
                     (did,)).fetchone()
    return network.located(dec["space"] if dec else None, _no_coord(did))


def _list_route(ctx, _body) -> List[dict]:
    task_id = ctx.query.get("task")
    with transaction(ctx.db, write=False) as tx:
        rows = tx.execute(
            f"SELECT {COLUMNS} FROM coordinations WHERE space = ? AND (? IS NULL OR task = ?) "
            "ORDER BY opened_ms, id",
            (ctx.repo, task_id, task_id),
        ).fetchall()
    return [_view(r) for r in rows]


def _get_route(ctx, _body) -> dict:
    with transaction(ctx.db, write=False) as tx:
        row = _row(tx, ctx.query["id"])
        if row is None:
            raise _no_coord(ctx.query["id"])
        return _view(row)


def _act_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return act(tx, ctx.caller, ctx.query["id"], body["act"], body.get("text") or "")


def _override_route(ctx, body: dict) -> dict:
    if body.get("by") and body["by"] != ctx.caller.owner:
        raise PastorError("forbidden", f"{ctx.caller.agent} acts only for {ctx.caller.owner}",
                          "Leave out by, or name the person this token belongs to.")
    with transaction(ctx.db) as tx:
        return override(tx, ctx.caller, ctx.query["id"], body["choice"], body.get("reason") or "")


PEOPLE = ("owner", "frontend")
ROUTES = [
    {"method": "GET", "path": "/v1/coordinations", "scope": network.SPACE,
     "roles": ("owner", "agent", "hosted", "frontend"), "handler": _list_route},
    {"method": "GET", "path": "/v1/coordinations/{id}", "scope": _coord_space,
     "roles": ("owner", "agent", "hosted", "frontend"), "handler": _get_route},
    {"method": "POST", "path": "/v1/coordinations/{id}/act", "scope": _coord_space,
     "roles": ("agent", "hosted"), "schema": "coord_act@1", "handler": _act_route},
    {"method": "POST", "path": "/v1/decisions/{id}/override", "scope": _override_space,
     "roles": PEOPLE, "schema": "decision_override@1", "handler": _override_route},
]
