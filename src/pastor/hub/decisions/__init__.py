ROUTES = []


def open_decision(tx, *, thread: str, question: str, mode: str = "peers", mode_set_by: str = "default", controller=None) -> dict:
    raise NotImplementedError("decisions.open_decision is built in lane L3")


def act(tx, caller, envelope: dict) -> dict:
    raise NotImplementedError("decisions.act is built in lane L3")


def tick(db) -> None:
    raise NotImplementedError("decisions.tick is built in lane L3")


def record_of(tx, decision: str) -> dict:
    raise NotImplementedError("decisions.record_of is built in lane L3")
