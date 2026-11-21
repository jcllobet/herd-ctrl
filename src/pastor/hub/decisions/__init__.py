from pastor.hub import threads
from pastor.hub.db import transaction
from pastor.platform import PastorError


def open_decision(tx, *, thread: str, question: str, mode: str = "peers", mode_set_by: str = "default", controller=None) -> dict:
    raise NotImplementedError("decisions.open_decision is built in lane L3")


def act(tx, caller, envelope: dict) -> dict:
    raise NotImplementedError("decisions.act is built in lane L3")


def tick(db) -> None:
    raise NotImplementedError("decisions.tick is built in lane L3")


def record_of(tx, decision: str) -> dict:
    raise NotImplementedError("decisions.record_of is built in lane L3")


def _open_thread(ctx, body: dict) -> dict:
    app = body["app"]
    if app == "chat" and "mode" in body:
        raise PastorError("invalid_input", "$.mode: a chat thread has no decision", "Leave out mode, or use app discuss.")
    mode_set_by = "default" if "mode" not in body else ("owners" if ctx.caller.role == "owner" else "parties")
    with transaction(ctx.db) as tx:
        thread = threads.open_with(tx, ctx.caller, app=app, topic=body["topic"], names=body["with"])
        decision = None if app == "chat" else open_decision(
            tx, thread=thread["id"], question=body["topic"], mode=body.get("mode", "peers"), mode_set_by=mode_set_by)
    return {"thread": {**thread, "decision": decision["id"] if decision else None}, "decision": decision}


ROUTES = [
    {"method": "POST", "path": "/v1/threads/open", "roles": ("agent", "owner"), "schema": "thread_open@1",
     "handler": _open_thread},
]
