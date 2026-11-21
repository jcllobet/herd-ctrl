import json
import os
import shlex
import time
from functools import lru_cache
from urllib.parse import urlsplit
import urllib.request
from typing import Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError

from hub import delivery, registry
from hub.db import transaction
from hub.events import append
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
    def __init__(self, url: str, token_file: str, timeout_s: float = 5.0, space=None):
        self.space, self.renewed, self.session_id = space, None, None
        self.url, self.token_file, self.timeout_s = url.rstrip("/"), token_file, timeout_s

    def __call__(self, action: str, **params):
        try:
            token = self._token()
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise BoardError("unauthorized", "cannot read the configured board credential") from exc
        return self._post(f"{self.url}/v1/{action}", token, params)

    def _token(self):
        with open(self.token_file, encoding="utf-8") as handle:
            value = handle.read().strip()
        if not self.space:
            return value
        session = json.loads(value)
        if session["url"] != self.url or self.space != "github.com/" + session["repo"].lower():
            raise BoardError("unauthorized", "bridge session and board do not match")
        if session["expires"] > time.time() + 30:
            return session["access_token"]
        if self.renewed is None or self.renewed["expires"] <= time.time() + 30 or self.session_id != session["session"]:
            origin = self.url.split("/boards/")[0]
            self.renewed = self._post(origin + "/auth/refresh", session["session"], {})
            self.session_id = session["session"]
        return self.renewed["access_token"]

    def _post(self, url, token, params):
        request = urllib.request.Request(
            url, data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                     "User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"})
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=self.timeout_s) as response:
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
    if "/boards/" in urlsplit(url).path:
        try:
            with open(token_file, encoding="utf-8") as handle:
                space = "github.com/" + json.load(handle)["repo"].lower()
        except (OSError, AttributeError, KeyError, ValueError, TypeError) as exc:
            raise BoardError("unauthorized", "expected a repository board session file") from exc
        return _client(url, token_file, space)
    return _client(url, token_file, None)


@lru_cache(maxsize=4)
def _client(url, token_file, space):
    return Board(url, token_file, space=space)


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
    "task.part_claimed": _claimed,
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


def sync(db, board: Optional[Board] = None) -> None:
    try:
        board = board or configured()
        if board is None:
            return
        push_parts(db, board)
        send_questions(db, board)
        route_requests(db, board)
        collect_answers(db, board)
    except BoardError as exc:
        log_event("board.unreachable", error=str(exc))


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
    {"method": "POST", "path": "/v1/board/ask", "roles": ("agent", "hosted"), "schema": "board_ask@1",
     "handler": _ask_route},
    {"method": "POST", "path": "/v1/board/answer", "roles": ("owner",), "schema": "board_answer@1",
     "handler": _answer_route},
]
