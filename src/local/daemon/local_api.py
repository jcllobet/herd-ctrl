from typing import Any, Callable, Dict, List, Tuple

from contract import parse
from local.daemon.hub import HubUnreachable, Refused
from local.daemon.model import READ, Session, parse_recipients, receipt_update, redact
from local.daemon.work import KINDS
from contract.platform import PastorError, log_event, new_id, now_ms

Result = Tuple[int, Any]
STATUS = {"invalid_input": 400, "unauthorized": 401, "forbidden": 403, "not_found": 404, "claim_lost": 409,
          "task_claimed": 409, "record_required": 409, "act_not_allowed": 409, "invalid_state": 409}
OFFLINE = {"error": "hub_unreachable", "message": "the Pastor hub cannot be reached right now",
           "hint": "Check the network and the hub URL the daemon was started with, then try again."}


def _hub(d, s: Session, path: str, body: dict) -> Result:
    try:
        return d.hub.call_as(s, path, body)
    except HubUnreachable:
        return 503, OFFLINE
    except Refused as refused:
        return refused.status, refused.payload


def _listed(value) -> List[str]:
    return [value] if isinstance(value, str) else list(value)


def send(d, s: Session, args: dict) -> Result:
    if s.space is None:
        s.space = d.hub.space_for(s)
    envelope = {"id": new_id(), "space": s.space, "from": s.agent, "to": parse_recipients(args["to"]),
                "act": args.get("act") or ("answer" if args.get("in_reply_to") else "say"),
                "text": redact(args["text"]), "urgency": args.get("urgency") or "interrupt"}
    for name in ("thread", "in_reply_to"):
        if args.get(name):
            envelope[name] = args[name]
    if args.get("reply_by_s") is not None:
        envelope["reply_by_ms"] = now_ms() + args["reply_by_s"] * 1000
    parse("envelope@1", envelope)
    if args.get("in_reply_to"):
        for e in d.state.mark_read(s, [args["in_reply_to"]]):
            d.hub.later(s, "/v1/receipts", receipt_update(e.id, READ))
    status, body = _hub(d, s, "/v1/send", envelope)
    queued = status >= 500 and status != 501
    log_event("daemon.sent", agent=s.agent, message=envelope["id"], status=status, queued=queued)
    if queued:
        d.hub.later(s, "/v1/send", envelope, keep=True)
        return 200, {"queued": True, "id": envelope["id"],
                     "note": "the hub is unreachable; the daemon will send this with the same id when it is back"}
    return status, body


def inbox(d, s: Session, args: dict) -> Result:
    status, body = _hub(d, s, "/v1/inbox", {"thread": args["thread"]} if args.get("thread") else {})
    if status == 200:
        ids = _message_ids(body)
        d.state.mark_read(s, ids)
        for mid in ids:
            d.hub.later(s, "/v1/receipts", receipt_update(mid, READ))
    return status, body


def _message_ids(body: Any) -> List[str]:
    items = body.get("messages", []) if isinstance(body, dict) else body if isinstance(body, list) else []
    ids = []
    for item in items:
        if isinstance(item, dict):
            message = item.get("message") if isinstance(item.get("message"), dict) else item
            if isinstance(message.get("id"), str):
                ids.append(message["id"])
    return ids


def discuss(d, s: Session, args: dict) -> Result:
    body = {"app": "discuss", "topic": args["topic"], "with": _listed(args["with"])}
    if args.get("mode"):
        body["mode"] = args["mode"]
    return _hub(d, s, "/v1/threads/open", body)


def _shareable(record: Any) -> Any:
    diff = record.get("diff") if isinstance(record, dict) else None
    if isinstance(diff, str) and redact(diff) != diff:
        raise PastorError("invalid_input", "$.record.diff: holds a secret-shaped value, which never leaves the laptop",
                          "Leave that file's hunks out of the diff, list it in withheld with why \"secret\", and "
                          "check in again. A successor never applies a withheld file.")
    return redact(record)


TASK_WRITES = {"renew": "renew", "checkin": "records", "complete": "records", "pause": "records"}


def task(d, s: Session, args: dict) -> Result:
    action, name = args["action"], args.get("task")
    if action == "create":
        return _hub(d, s, "/v1/tasks", {"text": args.get("text") or "", **({"id": name} if name else {})})
    if name is None:
        raise PastorError("invalid_input", f"$.task: {action} names a task", "Pass task, the id from task.ready.")
    if action in ("show", "records"):
        return _hub(d, s, f"/v1/tasks/{name}" + ("/records" if action == "records" else ""), None)
    if action in ("claim", "resume"):
        status, body = _hub(d, s, f"/v1/tasks/{name}/{action}", {})
        if status == 200 and isinstance(body, dict) and body.get("claim"):
            d.work.claimed(s, name, body)
            body = {k: v for k, v in body.items() if k != "claim"}
        return status, body
    held = s.claims.get(name)
    if held is None:
        raise PastorError("claim_lost", f"{s.agent} holds no claim on task {name}",
                          "Claim it first with pastor_task(action=\"claim\", task=...).")
    body = {"claim": held["claim"]}
    if action != "renew" and "record" in args:
        body["record"] = _shareable(args["record"])
    elif action in KINDS:
        try:
            body["record"] = d.work.record(s, name, held, KINDS[action], args.get("text") or "",
                                           "stopped" if action == "pause" else None)
        except HubUnreachable:
            return 503, OFFLINE
    if action == "complete" and args.get("text"):
        body["result"] = args["text"]
    status, answer = _hub(d, s, f"/v1/tasks/{name}/{TASK_WRITES[action]}", body)
    state = (answer.get("task") or {}).get("state") if status == 200 and isinstance(answer, dict) else None
    if state == "completed" or (isinstance(answer, dict) and answer.get("error") == "claim_lost"):
        d.state.keep_claim(s, name, None)
    elif state == "paused":
        held["paused"] = "stopped"
        d.state.keep_claim(s, name, held)
    elif state == "working" and action == "checkin":
        d.work.checked_in(s, name)
    return status, answer


def decide(d, s: Session, args: dict) -> Result:
    act = args["act"]
    envelope = {"id": new_id(), "from": s.agent, "to": [{"kind": "thread", "id": args["thread"]}],
                "thread": args["thread"], "act": act, "text": redact(args["text"])}
    if args.get("proposal") is not None:
        envelope["data"] = [{"schema": "plan@1", "value": parse("plan@1", redact(args["proposal"]))}]
    parse("envelope@1", envelope)
    return _hub(d, s, "/v1/decide", envelope)


def ask(d, s: Session, args: dict) -> Result:
    return _hub(d, s, "/v1/ask", {"id": new_id(), **args, "question": redact(args["question"])})


def status(d, s: Session, args: dict) -> Result:
    return 200, d.session_status(s)


TOOLS: Dict[str, Callable[..., Result]] = {
    "pastor_send": send, "pastor_inbox": inbox, "pastor_discuss": discuss, "pastor_task": task,
    "pastor_decide": decide, "pastor_status": status, "pastor_ask": ask,
}


def handle(d, tool: str, body: dict) -> Result:
    if tool not in TOOLS:
        return 404, PastorError("not_found", f"no Pastor tool {tool}", f"Tools: {', '.join(sorted(TOOLS))}.").as_dict()
    try:
        args = parse(f"tool.{tool}@1", body.get("arguments") or {})
        return TOOLS[tool](d, d.caller(body.get("caller") or {}), args)
    except PastorError as exc:
        return STATUS.get(exc.code, 400), exc.as_dict()
