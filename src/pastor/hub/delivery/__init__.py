ROUTES = []


def send(tx, caller, envelope: dict) -> dict:
    raise NotImplementedError("delivery.send is built in lane L2")


def inbox(tx, caller, after_seq=None, thread=None) -> list:
    raise NotImplementedError("delivery.inbox is built in lane L2")


def mark(tx, caller, message: str, state: str, via=None) -> dict:
    raise NotImplementedError("delivery.mark is built in lane L2")


def expire_due(db) -> None:
    raise NotImplementedError("delivery.expire_due is built in lane L2")
