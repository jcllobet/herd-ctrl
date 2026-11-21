import json
import os
import shlex
import time
from functools import lru_cache
from urllib.parse import urlsplit
import urllib.request
from typing import Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError

from hub import decisions, delivery, registry, tasks, threads
from hub.db import transaction
from hub.events import append
from hub.tasks import rules
from contract.platform import PastorError, log_event, new_id, now_ms

LEASE_S = 86400
SESSION = "session:pastor"
NOTICE = "pastor.notice@1"


class BoardError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code

    @property
    def unreachable(self) -> bool:
        return self.code in ("remote_error", "unauthorized", "forbidden", "upstream_error", "database_error")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Board:
    def __init__(self, url: str, credential: str):
        self.url = url.rstrip("/")
        self.token, self.refresh_token, self.expires = credential, None, 0
        self.space = None
        if "/boards/" in urlsplit(self.url).path:
            session = json.loads(credential)
            if session["url"] != self.url:
                raise BoardError("unauthorized", "bridge session belongs to another board")
            self.space = "github.com/" + session["repo"].lower()
            self.token, self.refresh_token = session["access_token"], session["session"]
            self.expires = float(session["expires"])

    def __call__(self, action: str, **params):
        if self.refresh_token and self.expires <= time.time() + 30:
            origin = self.url.split("/boards/")[0]
            renewed = self._post(origin + "/auth/refresh", self.refresh_token, {})
            self.token, self.expires = renewed["access_token"], renewed["expires"]
        return self._post(f"{self.url}/v1/{action}", self.token, params)

    def _post(self, url, token, params):
        request = urllib.request.Request(
            url, data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                     "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"})
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=5) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                with exc:
                    body = json.load(exc)
            except ValueError:
                body = {}
            raise BoardError(body.get("error", "remote_error"), body.get("message", f"HTTP {exc.code}")) from None
        except (OSError, URLError, ValueError) as exc:
            raise BoardError("remote_error", str(exc)) from None


def configured() -> Optional[Board]:
    url, token_file = os.environ.get("PASTOR_BOARD_URL"), os.environ.get("PASTOR_BOARD_TOKEN_FILE")
    if not (url and token_file):
        return None
    try:
        with open(token_file, encoding="utf-8") as handle:
            return _client(url, handle.read().strip())
    except (OSError, KeyError, AttributeError, TypeError, ValueError) as exc:
        raise BoardError("unauthorized", "cannot read the configured board credential") from exc


@lru_cache(maxsize=1)
def _client(url, credential):
    """Reuse a refreshed JWT until the operator changes the board URL or credential file."""
    return Board(url, credential)


def _link(db, part: str):
    with transaction(db, write=False) as tx:
        return tx.execute("SELECT * FROM board_links WHERE part = ?", (part,)).fetchone()


def _set_claim(db, part: str, claim: Optional[str]) -> None:
    with transaction(db) as tx:
        tx.execute("UPDATE board_links SET claim = ? WHERE part = ?", (claim, part))


def claim_task(board: Board, worker: str, target: int) -> Optional[str]:
    got = board("claim", worker=worker, task=target, lease=LEASE_S)
    return got["claim"] if got is not None else None


def _instruction(view: dict) -> str:
    who = f", assignee {view['assignee']}" if view.get("assignee") else ""
    return (f"{view['goal']}\nDone means: {view['done_means']}\n"
            f"Pastor part {view['id']} of task {view['task']}{who}")


def _opened(db, board: Board, view: dict) -> None:
    if _link(db, view["id"]) is not None:
        return
    links = [_link(db, part) for part in view.get("needs", [])]
    needs = [link["board_task"] for link in links if link]
    added = board("add", instruction=_instruction(view), needs=needs, key="pastor:" + view["id"])
    with transaction(db) as tx:
        tx.execute("INSERT INTO board_links(part, board_task) VALUES (?, ?) ON CONFLICT(part) DO NOTHING", (view["id"], added["id"]))
    log_event("board.part_added", part=view["id"], board_task=added["id"])


def _claimed(db, board: Board, view: dict, link) -> None:
    claim = claim_task(board, view["holder"], link["board_task"])
    if claim is None:
        board("note", task=link["board_task"], text=f"Claimed in Pastor by {view['holder']}; not claimable here.",
              author="pastor", actor_type="automation")
        return
    _set_claim(db, view["id"], claim)
    log_event("board.part_claimed", part=view["id"], board_task=link["board_task"], worker=view["holder"])


def _noted(text: Callable[[dict], str]):
    def apply(db, board: Board, view: dict, link) -> None:
        if link["claim"]:
            board("note", task=link["board_task"], text=text(view), claim=link["claim"])
        else:
            board("note", task=link["board_task"], text=text(view), author="pastor", actor_type="automation")
    return apply


def _ended(state: str):
    def apply(db, board: Board, view: dict, link) -> None:
        claim = link["claim"]
        if claim is None and state == "done" and view.get("holder"):
            claim = claim_task(board, view["holder"], link["board_task"])
        if claim is None:
            board("note", task=link["board_task"], text=f"Part {state} in Pastor.", author="pastor", actor_type="automation")
            return
        result = view.get("result") or f"{state} in Pastor"
        board("done" if state == "done" else "fail", task=link["board_task"], claim=claim,
              **({"result": result} if state == "done" else {"reason": result}))
        _set_claim(db, view["id"], None)
        log_event("board.part_" + state, part=view["id"], board_task=link["board_task"])
    return apply


def _released(db, board: Board, view: dict, link) -> None:
    if link["claim"]:
        board("fail", task=link["board_task"], claim=link["claim"], reason="Released in Pastor.")
        board("reopen", task=link["board_task"], author="pastor", actor_type="automation")
        _set_claim(db, view["id"], None)


SYNC: Dict[str, Callable] = {
    "task.part_wanted": _noted(lambda v: f"{v['holder']} wants this: {v['why']}"),
    "task.part_claimed": _claimed,
    "task.part_handover": _noted(lambda v: v["text"]),
    "task.part_started": _noted(lambda v: f"Started in Pastor by {v.get('holder')}."),
    "task.part_blocked": _noted(lambda v: f"Blocked in Pastor: {v.get('result') or 'no reason given'}"),
    "task.part_cleared": _noted(lambda v: "Unblocked in Pastor."),
    "task.part_escalated": _noted(lambda v: "Nobody claimed it in time; Pastor asked the owners."),
    "task.part_unblocked": _noted(lambda v: "An owner unblocked it in Pastor."),
    "task.part_done": _ended("done"),
    "task.part_dropped": _ended("dropped"),
    "task.part_released": _released,
    "task.part_lease_lapsed": _released,
}


def _pending_events(db, space) -> List[dict]:
    with transaction(db, write=False) as tx:
        row = tx.execute("SELECT event FROM board_cursor WHERE id = 1").fetchone()
        rows = tx.execute("SELECT id, type, data FROM events WHERE id > ? AND type LIKE 'task.part_%' "
                          "AND (? IS NULL OR space = ? COLLATE NOCASE) ORDER BY id "
                          "LIMIT 200", (row["event"] if row else "", space, space)).fetchall()
    return [{"id": r["id"], "type": r["type"], "data": json.loads(r["data"])} for r in rows]


def _advance(db, event: str) -> None:
    with transaction(db) as tx:
        tx.execute("INSERT INTO board_cursor(id, event) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET event = excluded.event",
                   (event,))


def push_parts(db, board: Board) -> None:
    for event in _pending_events(db, board.space):
        view = event["data"]
        try:
            if event["type"] == "task.part_opened":
                _opened(db, board, view)
            elif event["type"] in SYNC:
                link = _link(db, view["id"])
                if link is not None:
                    SYNC[event["type"]](db, board, view, link)
        except BoardError as exc:
            if exc.unreachable:
                raise
            log_event("board.sync_skipped", event=event["id"], type=event["type"], error=str(exc))
        _advance(db, event["id"])


def ask(tx, caller, part: str, question: str, destination: str = "slack") -> dict:
    if destination != "slack" and not (destination.startswith("session:") and len(destination) > 8):
        raise PastorError("invalid_input", "$.destination: must be slack or session:<name>",
                          "Use slack, or session:pastor to route the question to your owner through Pastor.")
    row = tx.execute("SELECT p.holder, t.space FROM task_parts p JOIN threads t ON t.id = p.task WHERE p.id = ?",
                     (part,)).fetchone()
    if row is None or caller.space not in (None, row["space"]):
        raise PastorError("not_found", f"no part {part}", "Use a part id from task.part_opened.")
    if row["holder"] != caller.agent:
        raise PastorError("forbidden", f"{caller.agent} does not hold part {part}",
                          "Only the part's holder asks for human input on it.")
    if tx.execute("SELECT 1 FROM board_links WHERE part = ?", (part,)).fetchone() is None:
        raise PastorError("invalid_state", f"part {part} is not on the taskboard yet",
                          "Retry in a few seconds, once the bridge has added it.")
    escalation = {"id": new_id("e_"), "space": row["space"], "owner": caller.owner, "part": part,
                  "destination": destination, "question": question, "state": "asked", "asked_ms": now_ms()}
    tx.execute("INSERT INTO escalations(id, space, owner, part, destination, question, asked_ms) "
               "VALUES (:id, :space, :owner, :part, :destination, :question, :asked_ms)", escalation)
    return escalation


def _escalation_event(tx, row, type: str, request=None, answer=None) -> None:
    thread = tx.execute("SELECT task FROM task_parts WHERE id = ?", (row["part"],)).fetchone()["task"]
    append(tx, space=row["space"], type=type, actor=delivery.HUB, thread=thread,
           data={"escalation": row["id"], "destination": row["destination"], "request": request, "answer": answer})


def _tell(tx, row, to: str, text: str, notice: str, **fields) -> None:
    thread = tx.execute("SELECT task FROM task_parts WHERE id = ?", (row["part"],)).fetchone()["task"]
    data = [{"schema": NOTICE, "value": {"notice": notice, "task": thread, "part": row["part"],
                                         "escalation": row["id"], **fields}}]
    delivery.notify(tx, thread=thread, to=[to], text=text, data=data)


def _escalations(db, space, sql: str) -> list:
    with transaction(db, write=False) as tx:
        return tx.execute("SELECT e.*, l.board_task AS linked, l.claim FROM escalations e JOIN board_links l "
                          f"ON l.part = e.part WHERE {sql} AND (? IS NULL OR e.space = ? COLLATE NOCASE) "
                          "ORDER BY e.asked_ms", (space, space)).fetchall()


def send_questions(db, board: Board) -> None:
    for row in _escalations(db, board.space, "e.state = 'asked' AND e.board_request IS NULL"):
        if not row["claim"]:
            continue
        session = None if row["destination"] == "slack" else row["destination"].split(":", 1)[1]
        task = board("ask", task=row["linked"], claim=row["claim"], question=row["question"], session=session)
        request = task["request"]["id"]
        with transaction(db) as tx:
            tx.execute("UPDATE escalations SET board_task = ?, board_request = ? WHERE id = ?",
                       (row["linked"], request, row["id"]))
            tx.execute("UPDATE board_links SET claim = NULL WHERE part = ?", (row["part"],))
            _escalation_event(tx, row, "escalation.asked", request=request)
        log_event("board.asked", escalation=row["id"], request=request, destination=row["destination"])


def route_requests(db, board: Board) -> None:
    while True:
        note = board("next_notification", destination=SESSION)
        if note is None:
            return
        with transaction(db) as tx:
            row = tx.execute("SELECT * FROM escalations WHERE board_request = ? AND (? IS NULL OR space = ? COLLATE NOCASE)",
                             (note["id"], board.space, board.space)).fetchone()
            if row is not None:
                reply = shlex.join(["taskboard", "answer", str(note["id"]), "your answer",
                                    "--as", "human", "--name=" + row["owner"]])
                _tell(tx, row, row["owner"], f"Your agent {note['worker']} asks on taskboard task {note['task_id']} "
                      f"(request {note['id']}): {note['question']}\nAnswer with POST /v1/board/answer "
                      f"{{\"request\": {note['id']}, \"text\": ...}} or run {reply}",
                      "board_question", request=note["id"])
        if row is not None:
            board("ack_notification", request=note["id"], destination=SESSION)


def collect_answers(db, board: Board) -> None:
    for row in _escalations(db, board.space, "e.state = 'asked' AND e.board_request IS NOT NULL"):
        notes = board("show", task=row["board_task"])["notes"]
        answer = next((n for n in notes if n.get("kind") == "answer" and n.get("request_id") == row["board_request"]),
                      None)
        if answer is None:
            continue
        with transaction(db) as tx:
            holder = tx.execute("SELECT holder FROM task_parts WHERE id = ?", (row["part"],)).fetchone()["holder"]
            tx.execute("UPDATE escalations SET state = 'answered', answer = ?, answered_ms = ? WHERE id = ?",
                       (answer["text"], now_ms(), row["id"]))
            _escalation_event(tx, row, "escalation.answered", request=row["board_request"], answer=answer["text"])
            if holder:
                _tell(tx, row, holder, f"{answer['author']} answered your question on part {row['part']} "
                      f"({row['question']}): {answer['text']}", "board_answer", request=row["board_request"])
        claim = claim_task(board, holder, row["board_task"]) if holder else None
        with transaction(db) as tx:
            tx.execute("UPDATE board_links SET claim = ? WHERE part = ?", (claim, row["part"]))
            tx.execute("UPDATE escalations SET state = 'applied' WHERE id = ?", (row["id"],))
            _escalation_event(tx, row, "escalation.applied", request=row["board_request"], answer=answer["text"])


def max_running() -> int:
    return int(os.environ.get("PASTOR_BOARD_MAX_RUNNING", "1"))


def _room(tx, scope: Optional[str]) -> Optional[str]:
    scope = scope or os.environ.get("PASTOR_BOARD_SPACE")
    row = tx.execute("SELECT space FROM agents WHERE role IN ('agent', 'hosted') AND presence <> ? AND space IS NOT NULL "
                     "AND (? IS NULL OR space = ? COLLATE NOCASE) ORDER BY presence_ms DESC, id LIMIT 1",
                     (registry.OFFLINE, scope, scope)).fetchone()
    return row["space"] if row else None


def _live(tx, space: str) -> List[str]:
    rows = tx.execute("SELECT id FROM agents WHERE space = ? AND role IN ('agent', 'hosted') AND presence <> ? "
                      "ORDER BY id", (space, registry.OFFLINE))
    return [row["id"] for row in rows]


def _offer_text(view: dict, board_task: int) -> str:
    return (f"New task on the team taskboard (board task {board_task}), nobody owns it yet: {view['goal']}\n"
            f"If you want it, claim it and say why: pastor_decide(thread=\"{view['task']}\", act=\"claim\", "
            f"part=\"{view['id']}\", text=\"why you should take it\"). One owner per task, and you may hold "
            f"{max_running()} running board task(s) at a time. Finish with act=\"step_done\" and the result as text. "
            f"If another agent fits it better, or you want a task someone else holds, ask with act=\"handover\" on its "
            "part and say why.")


def _intake_one(tx, item: dict, scope: Optional[str]) -> Optional[str]:
    space = _room(tx, scope)
    parties = _live(tx, space) if space else []
    if not parties:
        return None
    goal = item["instruction"]
    first = goal.strip().splitlines()[0].strip() if goal.strip() else f"board task {item['id']}"
    thread = threads.open_thread(tx, space=space, app="task", topic=tasks._cut(first, 200), opened_by=parties[0],
                                 parties=parties)["id"]
    append(tx, space=space, type="task.posted", actor=delivery.HUB, thread=thread,
           data={"task": thread, "goal": goal, "constraints": "", "posted_by": "taskboard", "parties": parties,
                 "mode": "first_come", "board_task": item["id"]})
    planned = [rules.Planned(goal, "Done on the taskboard", (), None, ())]
    append(tx, space=space, type="task.plan_reported", actor=delivery.HUB, thread=thread,
           data={"task": thread, "decision": None, "record": None, "decided_by": "taskboard", "provisional": False,
                 "owners": [], "parties": parties, "board_task": item["id"], "parts": [p.as_json() for p in planned]})
    (part,) = tasks._open_parts(tx, tasks._task(tx, thread), None, planned, kind="board_offer",
                                notice=lambda view: _offer_text(view, item["id"]))
    tx.execute("INSERT INTO board_links(part, board_task) VALUES (?, ?)", (part, item["id"]))
    tx.execute("INSERT INTO board_intake(board_task, part) VALUES (?, ?)", (item["id"], part))
    append(tx, space=space, type="board.task_offered", actor=delivery.HUB, thread=thread,
           data={"board_task": item["id"], "task": thread, "part": part, "goal": goal, "offered_to": parties})
    return part


def intake(db, board: Board) -> None:
    items = board("list")
    with transaction(db) as tx:
        if tx.execute("SELECT 1 FROM board_intake LIMIT 1").fetchone() is None:
            floor = max([item["id"] for item in items], default=0)
            tx.execute("INSERT INTO board_intake(board_task, part) VALUES (?, NULL)", (floor,))
            log_event("board.intake_floor", board_task=floor)
            return
        floor = tx.execute("SELECT min(board_task) FROM board_intake").fetchone()[0]
        known = {r[0] for r in tx.execute("SELECT board_task FROM board_intake UNION SELECT board_task FROM board_links")}
    for item in items:
        if item["id"] <= floor or item["id"] in known or item["state"] != "open" or item.get("target"):
            continue
        with transaction(db) as tx:
            part = _intake_one(tx, item, board.space)
        if part:
            board("note", task=item["id"], text="Pastor offered this task to the agents in the room.", author="pastor",
                  actor_type="automation")
            log_event("board.task_offered", board_task=item["id"], part=part)


def _intake_part(tx, part: str):
    return tx.execute("SELECT board_task FROM board_intake WHERE part = ?", (part,)).fetchone()


def _one_running(tx, caller, task, row, why: str) -> None:
    if _intake_part(tx, row["id"]) is None:
        return
    held = [r["id"] for r in tx.execute(
        f"SELECT p.id FROM task_parts p JOIN board_intake i ON i.part = p.id WHERE p.holder = ? AND p.status IN "
        f"({', '.join('?' * len(rules.HELD))}) AND p.id <> ?", (caller.agent, *rules.HELD, row["id"]))]
    if len(held) >= max_running():
        raise PastorError("invalid_state", f"{caller.agent} already holds board task part(s) {', '.join(held)}",
                          "Finish it with step_done first, or ask another agent to take it over with act=handover.")
    append(tx, space=task.space, type="task.part_wanted", actor=caller.agent, thread=task.id,
           data={"id": row["id"], "task": task.id, "holder": caller.agent,
                 "why": why or "no reason given"})


def handover(tx, caller, part: str, why: str) -> dict:
    task, row = tasks._part(tx, caller, part)
    if _intake_part(tx, part) is None:
        raise PastorError("invalid_state", f"part {part} is not a taskboard task", "Handover works on board task parts.")
    if row["status"] not in rules.HELD:
        raise PastorError("invalid_state", f"part {part} has no holder", "Claim it instead.")
    others = [p for p in task.parties if p != caller.agent]
    if caller.agent == row["holder"]:
        giver, taker = caller.agent, next((p for p in others if registry.presence_of(tx, p) != registry.OFFLINE), None)
    else:
        giver, taker = row["holder"], caller.agent
    if taker is None or caller.agent not in task.parties:
        raise PastorError("invalid_state", f"nobody can take over part {part}", "Ask a party of the task.")
    deciding = taker if caller.agent == giver else giver
    room = threads.open_thread(tx, space=task.space, app="discuss", topic=tasks._cut(f"Handover: {row['goal']}", 200),
                               opened_by=caller.agent, parties=[caller.agent, deciding])["id"]
    question = tasks._cut(f"{caller.agent} asks to move board task part {part} ({row['goal']}) from {giver} to {taker}, "
                          f"because: {why}. {deciding} agrees with act=decide.", 1000)
    decision = decisions.open_decision(tx, thread=room, question=question, mode="first_come", controller=deciding,
                                       shared=[deciding])
    decisions.act(tx, caller, {"id": new_id(), "from": caller.agent, "to": [{"kind": "thread", "id": room}],
                               "thread": room, "act": "share_context", "text": f"Why: {why}"})
    tx.execute("INSERT INTO board_handovers(decision, part, giver, taker, why) VALUES (?, ?, ?, ?, ?)",
               (decision["id"], part, giver, taker, why))
    data = {"part": part, "task": task.id, "giver": giver, "taker": taker, "asked_by": caller.agent, "why": why,
            "thread": room, "decision": decision["id"]}
    append(tx, space=task.space, type="board.handover_asked", actor=caller.agent, thread=task.id, data=data)
    append(tx, space=task.space, type="task.part_handover", actor=caller.agent, thread=task.id,
           data={"id": part, "text": f"{caller.agent} asks to hand this from {giver} to {taker}: {why}"})
    delivery.notify(tx, thread=room, to=[deciding], data=[{"schema": NOTICE, "value": {"notice": "handover_asked", **data}}],
                    text=f"{caller.agent} asks to move board task part {part} ({row['goal']}) from {giver} to {taker}. "
                         f"Why: {why}\nTo agree: pastor_decide(thread=\"{room}\", act=\"decide\", text=\"your reason\"). "
                         "To refuse, do nothing; the request lapses at its deadline. Nobody releases the part by hand: "
                         "once the owners' veto window passes, Pastor moves it and tells both agents.")
    return data


def _on_handover(tx, event: dict) -> None:
    if event["type"] != "decision.made":
        return
    ask = tx.execute("SELECT * FROM board_handovers WHERE decision = ? AND state = 'asked'",
                     (event["data"]["decision"],)).fetchone()
    if ask is None:
        return
    row = tasks._row(tx, ask["part"])
    task = tasks._task(tx, row["task"])
    held = row["status"] in rules.HELD and row["holder"] == ask["giver"]
    moved = held or row["status"] == rules.OPEN
    tx.execute("UPDATE board_handovers SET state = ? WHERE decision = ?", ("moved" if moved else "stale", ask["decision"]))
    if not moved:
        append(tx, space=task.space, type="task.part_handover", actor=delivery.HUB, thread=task.id,
               data={"id": ask["part"], "text": f"Handover to {ask['taker']} agreed too late: the part is "
                                                f"{row['status']}{' by ' + row['holder'] if row['holder'] else ''}."})
        return
    reserve = {"assignee": ask["taker"], "reserved_until_ms": now_ms() + rules.reservation_ms(rules.policy(), 0)}
    if held:
        tasks._move(tx, task, row, "RELEASE", delivery.HUB, holder=None, claim_hash=None, deadline_ms=None, **reserve)
    else:
        tx.execute("UPDATE task_parts SET assignee = ?, reserved_until_ms = ?, updated_ms = ? WHERE id = ?",
                   (reserve["assignee"], reserve["reserved_until_ms"], now_ms(), ask["part"]))
    data = {"part": ask["part"], "giver": ask["giver"], "taker": ask["taker"], "why": ask["why"],
            "decision": ask["decision"]}
    append(tx, space=task.space, type="board.handover_agreed", actor=delivery.HUB, thread=task.id,
           data={"task": task.id, **data})
    append(tx, space=task.space, type="task.part_handover", actor=delivery.HUB, thread=task.id,
           data={"id": ask["part"], "text": f"Handover agreed: {ask['giver']} gives this to {ask['taker']}."})
    tasks._tell(tx, task, [ask["giver"]], f"Handover agreed: stop work on part {ask['part']} ({row['goal']}); "
                f"{ask['taker']} takes it.", "handover_done", **data)
    tasks._tell(tx, task, [ask["taker"]], f"Handover agreed: part {ask['part']} ({row['goal']}) is reserved for you. "
                f"Claim it now: pastor_decide(thread=\"{task.id}\", act=\"claim\", part=\"{ask['part']}\", "
                "text=\"taking it over\").", "handover_done", **data)


def sync(db, board: Optional[Board] = None) -> None:
    try:
        board = board or configured()
        if board is None:
            return
        intake(db, board)
        push_parts(db, board)
        send_questions(db, board)
        route_requests(db, board)
        collect_answers(db, board)
    except BoardError as exc:
        log_event("board.unreachable", error=str(exc))


def _handover_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return handover(tx, ctx.caller, body["part"], body["why"])


def _ask_route(ctx, body: dict) -> dict:
    with transaction(ctx.db) as tx:
        return ask(tx, ctx.caller, body["part"], body["question"], body.get("destination", "slack"))


def _answer_route(ctx, body: dict) -> dict:
    with transaction(ctx.db, write=False) as tx:
        row = tx.execute("SELECT owner, space FROM escalations WHERE board_request = ?", (body["request"],)).fetchone()
    if row is None or row["owner"] != ctx.caller.owner:
        raise PastorError("not_found", f"no board request {body['request']} for {ctx.caller.owner}",
                          "Answer the request id from your board_question notice.")
    try:
        board = configured()
        if board is None:
            raise PastorError("invalid_state", "the taskboard bridge is off", "Set PASTOR_BOARD_URL and PASTOR_BOARD_TOKEN_FILE.")
        if board.space and row["space"].lower() != board.space:
            raise PastorError("not_found", "request belongs to another space", "Use the board for this repository.")
        return board("answer", request=body["request"], text=body["text"], author=ctx.caller.owner, actor_type="human")
    except BoardError as exc:
        raise PastorError("invalid_state", f"the taskboard refused the answer: {exc}", "Read the board task and retry.")


ROUTES = [
    {"method": "POST", "path": "/v1/board/handover", "roles": ("agent", "hosted"), "schema": "board_handover@1",
     "handler": _handover_route},
    {"method": "POST", "path": "/v1/board/ask", "roles": ("agent", "hosted"), "schema": "board_ask@1",
     "handler": _ask_route},
    {"method": "POST", "path": "/v1/board/answer", "roles": ("owner",), "schema": "board_answer@1",
     "handler": _answer_route},
]


tasks.claim_rule(_one_running)
decisions.subscribe("board", _on_handover)
