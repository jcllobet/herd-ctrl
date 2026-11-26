import re
from typing import Dict, Iterable, List, Optional, Tuple

from contract import regions
from contract.platform import PastorError, log_event, new_id, now_ms
from hub import board, delivery, network, registry
from hub.board import chart as task_chart
from hub.db import transaction
from hub.events import append
from hub.intents import chart

LIVE = ("held", "parked")
LABEL = "pastor.intent"
LABEL_MAX = 256
LANDED_SHOWN = 10
TASK_REGIONS = 500
TASK_REGIONS_PER_MINUTE = 200
COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
EVENT = {"ON_MAIN": "intent.released", "CONTROLLER_STOPPED": "intent.parked", "NEXT_CONTROLLER": "intent.moved",
         "BACK_ON_BOARD": "intent.freed", "TASK_ENDED": "intent.freed"}
WAITING = {"blocked": "for a person's answer", "ready": "on the board", "taken": "with a Board client outside Pastor"}
COLUMNS = "id, space, file, region, task, holder, note, state, landed_commit, since_ms, updated_ms"
Wanted = List[Tuple[str, str]]


def _view(row) -> dict:
    return {"file": row["file"], "region": row["region"], "holder": row["holder"], "task": row["task"],
            "state": row["state"], "note": row["note"], "since_ms": row["since_ms"]}


def _wanted(edits: Iterable[dict]) -> Wanted:
    wanted: Wanted = []
    for edit in edits:
        if not regions.is_file(edit["file"]):
            raise PastorError("invalid_input", f"$.edits: {edit['file']!r} is not a path inside the repository",
                              "Name the file by its path from the repository's top folder, with / between parts.")
        for region in edit["regions"]:
            if not regions.is_region(region):
                raise PastorError("invalid_input", f"$.edits: {region!r} is not a region",
                                  "A region is * for the whole file, <module> for code outside any function or "
                                  "class, or a symbol such as deliver or Cart.total.")
            wanted.append((edit["file"], region))
    return list(dict.fromkeys(wanted))


def _live_in(tx, space: str, files: Iterable[str]) -> list:
    files = sorted(set(files))
    return tx.execute(f"SELECT {COLUMNS} FROM intents WHERE space = ? AND file IN ({','.join('?' * len(files))}) "
                      "AND state IN ('held', 'parked') ORDER BY since_ms, id", (space, *files)).fetchall()


def _clashes(live: list, wanted: Wanted, mine: Iterable[str]) -> List[Tuple[str, str, object]]:
    mine = set(mine)
    return [(file, region, row) for file, region in wanted for row in live
            if row["file"] == file and row["task"] not in mine and regions.overlaps(row["region"], region)]


def _move(tx, row, event: str, actor: str, **changes) -> None:
    to = chart.next(row["state"], event)
    if to is None:
        raise PastorError("invalid_state", f"intent {row['id']} is {row['state']} and cannot take {event}")
    sets = {"state": to, "updated_ms": now_ms(), **changes}
    tx.execute(f"UPDATE intents SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ? AND state = ?",
               (*sets.values(), row["id"], row["state"]))
    after = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE id = ?", (row["id"],)).fetchone()
    append(tx, space=after["space"], type=EVENT[event], actor=actor, thread=after["task"],
           data={**_view(after), "commit": after["landed_commit"]})
    log_event(EVENT[event], task=after["task"], file=after["file"], region=after["region"])


def moved_to(row, agent: str) -> Optional[str]:
    who = row["controller"] or row["paused_by"]
    return who if who and who != agent else None


def _lost(row, agent: str) -> PastorError:
    who = moved_to(row, agent)
    if who:
        return PastorError("task_moved", f"task {row['id']} moved to {who}",
                           "Stop editing and pushing for that task: its regions belong to its new controller. "
                           "Claim or resume a task before you edit again.")
    return PastorError("claim_lost", f"task {row['id']} is {row['state']}, so {agent} does not control it now",
                       "Resume it if you paused it, or claim a ready task, before you edit.")


def _task(tx, caller, task: str, claim: str):
    row = board.tasks.task_row(tx, task)
    if not board.tasks.holds(row, caller.agent, claim):
        raise _lost(row, caller.agent)
    return row


def _holder(row) -> dict:
    return {"task": row["task"], "agent": row["holder"], "note": row["note"], "file": row["file"],
            "region": row["region"], "state": row["state"]}


def _deny(tx, caller, task, wanted: Wanted, clashes) -> dict:
    file, region, held = clashes[0]
    holder = _holder(held)
    why = "parked on" if held["state"] == "parked" else "held by"
    reason = (f"Pastor: {regions.label(file, region)} overlaps {regions.label(held['file'], held['region'])}, "
              f"{why} task {held['task']} \"{held['note']}\" ({held['holder']}) until its change is on origin/main. "
              "Work on another part of the file, or wait and try again later.")
    append(tx, space=task["space"], type="intent.denied", actor=caller.agent, thread=held["task"],
           data={"file": file, "region": region, "state": "denied", "task": task["id"], "agent": caller.agent,
                 "note": task["title"], "wanted": [regions.label(f, r) for f, r in wanted], "holder": holder})
    log_event("intent.denied", task=task["id"], holder=held["task"], file=file, region=region)
    coord_id = None
    if held["state"] == "held" and held["holder"] != caller.agent:
        from hub import conflicts
        coord = conflicts.open_from_denial(
            tx,
            space=task["space"],
            holder_task=held["task"],
            holder_agent=held["holder"],
            requester_task=task["id"],
            requester_agent=caller.agent,
            file=file,
            region=region,
            note=task["title"],
        )
        coord_id = coord["id"]
    out = {"granted": False, "reason": reason, "holder": holder}
    if coord_id is not None:
        out["coordination"] = coord_id
    return out


def landed(tx, space: str, files: Iterable[str]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for file in sorted(set(files)):
        rows = tx.execute("SELECT DISTINCT landed_commit FROM intents WHERE space = ? AND file = ? "
                          "AND state = 'released' ORDER BY updated_ms DESC LIMIT ?",
                          (space, file, LANDED_SHOWN)).fetchall()
        out[file] = [row["landed_commit"] for row in rows]
    return out


def _within_limits(tx, task: str, adding: int, now: int) -> None:
    held, recent = tx.execute("SELECT COUNT(*) FILTER (WHERE state IN ('held', 'parked')), COUNT(*) FILTER (WHERE "
                              "since_ms > ?) FROM intents WHERE task = ?", (now - 60_000, task)).fetchone()
    if held + adding > TASK_REGIONS:
        raise PastorError("invalid_state", f"task {task} would hold {held + adding} parts of files, more than the "
                          f"{TASK_REGIONS} one task may hold", "Push the finished parts to main so Pastor releases "
                          "them, then edit again.")
    if recent + adding > TASK_REGIONS_PER_MINUTE:
        raise PastorError("invalid_state", f"task {task} took {recent} parts of files in the last minute, and "
                          f"{TASK_REGIONS_PER_MINUTE} is the most one task may take in a minute", "Wait a minute, "
                          "then edit again.")


def request(tx, caller, task_id: str, claim: str, edits: List[dict]) -> dict:
    task = _task(tx, caller, task_id, claim)
    wanted = _wanted(edits)
    live = _live_in(tx, task["space"], (file for file, _ in wanted))
    clashes = _clashes(live, wanted, [task["id"]])
    if clashes:
        return _deny(tx, caller, task, wanted, clashes)
    have = {(row["file"], row["region"]) for row in live if row["task"] == task["id"]}
    fresh = [(file, region) for file, region in wanted if (file, region) not in have]
    now = now_ms()
    if fresh:
        _within_limits(tx, task["id"], len(fresh), now)
    for file, region in fresh:
        id = new_id("i_")
        tx.execute(f"INSERT INTO intents({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                   (id, task["space"], file, region, task["id"], caller.agent, task["title"], chart.INITIAL, now, now))
        row = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE id = ?", (id,)).fetchone()
        append(tx, space=task["space"], type="intent.granted", actor=caller.agent, thread=task["id"], data=_view(row))
        log_event("intent.granted", task=task["id"], file=file, region=region)
    return {"granted": True, "landed": landed(tx, task["space"], (file for file, _ in wanted))}


def check(tx, caller, space: str, edits: List[dict], claims: List[dict], former: List[str]) -> dict:
    wanted = _wanted(edits)
    mine, former = [], list(former)
    for held in claims:
        row = tx.execute(f"SELECT {board.tasks.COLUMNS} FROM tasks WHERE id = ? AND space = ?",
                         (held["task"], space)).fetchone()
        if row is None:
            continue
        if board.tasks.holds(row, caller.agent, held["claim"]):
            mine.append(row["id"])
        else:
            former.append(row["id"])
    files = [file for file, _ in wanted]
    blocked = [{"file": file, "region": region, "holder": _holder(row)}
               for file, region, row in _clashes(_live_in(tx, space, files), wanted, mine)]
    for task in dict.fromkeys(former):
        row = tx.execute(f"SELECT {board.tasks.COLUMNS} FROM tasks WHERE id = ? AND space = ?",
                         (task, space)).fetchone()
        who = moved_to(row, caller.agent) if row is not None else None
        if who is None:
            continue
        worked = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE task = ? ORDER BY since_ms, id", (task,)).fetchall()
        for file, region, held in _clashes(worked, wanted, []):
            blocked.append({"file": file, "region": region, "moved": f"task {task} moved to {who}",
                            "holder": {**_holder(held), "agent": who, "state": "moved"}})
    return {"blocked": blocked}


def release(tx, caller, task_id: str, claim: str, commit: str, named: List[dict]) -> dict:
    task = _task(tx, caller, task_id, claim)
    if not COMMIT.match(commit):
        raise PastorError("invalid_input", f"$.commit: {commit!r} is not a full commit id",
                          "Send the full hex id of the commit that is on origin/main.")
    released = []
    for item in named:
        row = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE task = ? AND file = ? AND region = ? AND state = 'held'",
                         (task["id"], item["file"], item["region"])).fetchone()
        if row is not None:
            _move(tx, row, "ON_MAIN", caller.agent, landed_commit=commit)
            released.append(regions.label(row["file"], row["region"]))
    return {"released": released}


def live(tx, space: str, task: Optional[str] = None) -> List[dict]:
    rows = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE space = ? AND state IN ('held', 'parked') "
                      "AND (? IS NULL OR task = ?) ORDER BY file, since_ms, id", (space, task, task)).fetchall()
    return [_view(row) for row in rows]


def follow_task(tx, before, after, event: str) -> None:
    moved = after["state"] in task_chart.RUNNING and (
        before["state"] not in task_chart.RUNNING or before["controller"] != after["controller"])
    if after["state"] in task_chart.RUNNING and not moved:
        return
    if moved:
        step, states = "NEXT_CONTROLLER", ("parked",)
    elif event == "PARK_DEADLINE":
        step, states = "BACK_ON_BOARD", ("parked",)
    elif after["state"] in task_chart.FINAL or after["state"] == "failed":
        step, states = "TASK_ENDED", LIVE
    else:
        step, states = "CONTROLLER_STOPPED", ("held",)
    rows = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE task = ? AND state IN ({','.join('?' * len(states))}) "
                      "ORDER BY since_ms, id", (after["id"], *states)).fetchall()
    for row in rows:
        if step == "NEXT_CONTROLLER":
            _move(tx, row, step, after["controller"], holder=after["controller"])
        else:
            _move(tx, row, step, "hub")


def free_unclaimed(tx, now: int) -> None:
    rows = tx.execute(f"SELECT i.{', i.'.join(COLUMNS.split(', '))}, t.state AS waiting FROM intents i JOIN tasks t "
                      f"ON t.id = i.task WHERE i.state = 'parked' AND t.state IN ({','.join('?' * len(WAITING))}) "
                      "AND t.updated_ms <= ? ORDER BY t.updated_ms, i.task, i.since_ms",
                      (*WAITING, now - board.tasks.park_ms())).fetchall()
    freed: Dict[str, list] = {}
    for row in rows:
        _move(tx, row, "BACK_ON_BOARD", "hub")
        freed.setdefault(row["task"], []).append(row)
    for task, held in freed.items():
        owner = network.owner_of(held[0]["holder"])
        if network.member_of(tx, owner):
            delivery.notify(tx, thread=task, space=held[0]["space"], to=[owner], urgency="normal",
                            text=f"Task {task} waited {WAITING[held[0]['waiting']]} for the park time "
                                 f"with nobody working on it, so the parts of files it held are free for other tasks: "
                                 f"{_label(held)}.")


def _label(rows) -> str:
    names = [regions.label(row["file"], row["region"]) for row in rows]
    shown, text = 0, ""
    for name in names:
        rest = len(names) - shown - 1
        candidate = (text + ", " if text else "") + name
        if len(candidate) + (len(f" +{rest} more") if rest else 0) > LABEL_MAX:
            break
        text, shown = candidate, shown + 1
    return text + (f" +{len(names) - shown} more" if shown < len(names) else "") if text else f"+{len(names)} more"


def sync_labels(db) -> None:
    with transaction(db, write=False) as tx:
        tasks = {row["task"] for row in tx.execute(
            "SELECT task FROM intents WHERE state IN ('held', 'parked') UNION SELECT task FROM intent_labels")}
    for task in sorted(tasks):
        try:
            with transaction(db) as tx:
                rows = tx.execute(f"SELECT {COLUMNS} FROM intents WHERE task = ? AND state IN ('held', 'parked') "
                                  "ORDER BY since_ms, id", (task,)).fetchall()
                wanted = _label(rows) if rows else None
                had = tx.execute("SELECT value FROM intent_labels WHERE task = ?", (task,)).fetchone()
                if (had["value"] if had else None) == wanted:
                    continue
                board_task = board.tasks.task_row(tx, task)["board_task"]
                delivery.call(tx, "set_labels", board_task, set={LABEL: wanted} if wanted else None,
                           unset=None if wanted else [LABEL])
                if wanted:
                    tx.execute("INSERT INTO intent_labels(task, value) VALUES (?, ?) "
                               "ON CONFLICT(task) DO UPDATE SET value = excluded.value", (task, wanted))
                else:
                    tx.execute("DELETE FROM intent_labels WHERE task = ?", (task,))
        except PastorError as exc:
            log_event("intent.label_failed", task=task, error=exc.code)


def _in_transaction(fn, write: bool = True):
    def handler(ctx, body: Optional[dict] = None):
        with transaction(ctx.db, write=write) as tx:
            return fn(tx, ctx, body)
    return handler


def _task_space(tx, ctx, body: dict) -> network.Located:
    row = tx.execute("SELECT space FROM tasks WHERE id = ?", (body["task"],)).fetchone()
    return network.located(row["space"] if row else None, board.tasks.no_task(body["task"]))


def _listed_space(tx, ctx, body) -> str:
    named = ctx.query.get("repo")
    return registry.normalize_space(named) if named else ctx.caller.space or network.SPACE


ROUTES = [
    {"method": "POST", "path": "/v1/intents/request", "scope": _task_space, "roles": ("agent", "hosted"),
     "schema": "intent_request@1",
     "handler": _in_transaction(lambda tx, ctx, body: request(tx, ctx.caller, body["task"], body["claim"],
                                                              body["edits"]))},
    {"method": "POST", "path": "/v1/intents/check", "scope": network.OWN, "roles": ("agent", "hosted"),
     "schema": "intent_check@1",
     "handler": _in_transaction(lambda tx, ctx, body: check(tx, ctx.caller, ctx.repo, body["edits"],
                                                            body.get("tasks") or [], body.get("former") or []),
                                write=False)},
    {"method": "POST", "path": "/v1/intents/release", "scope": _task_space, "roles": ("agent", "hosted"),
     "schema": "intent_release@1",
     "handler": _in_transaction(lambda tx, ctx, body: release(tx, ctx.caller, body["task"], body["claim"],
                                                              body["commit"], body["intents"]))},
    {"method": "GET", "path": "/v1/intents", "scope": _listed_space, "roles": ("owner", "agent", "hosted", "frontend"),
     "handler": _in_transaction(lambda tx, ctx, body: {"intents": live(tx, ctx.repo, ctx.query.get("task"))},
                                write=False)},
]

board.tasks.on_move(follow_task)
