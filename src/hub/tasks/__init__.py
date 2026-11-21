ROUTES = []


def post_task(tx, caller, body: dict) -> dict:
    raise NotImplementedError("tasks.post_task is built in lane L4")


def claim(tx, caller, part: str) -> dict:
    raise NotImplementedError("tasks.claim is built in lane L4")


def renew(tx, caller, part: str, claim: str, epoch: int) -> dict:
    raise NotImplementedError("tasks.renew is built in lane L4")


def finish(tx, caller, part: str, claim: str, epoch: int, result: str) -> dict:
    raise NotImplementedError("tasks.finish is built in lane L4")


def block(tx, caller, part: str, claim: str, epoch: int) -> dict:
    raise NotImplementedError("tasks.block is built in lane L4")


def release(tx, caller, part: str, claim: str, epoch: int) -> dict:
    raise NotImplementedError("tasks.release is built in lane L4")


def expire_leases(db) -> None:
    raise NotImplementedError("tasks.expire_leases is built in lane L4")


def veto_plan(tx, caller, task: str) -> dict:
    raise NotImplementedError("tasks.veto_plan is built in lane L4")
