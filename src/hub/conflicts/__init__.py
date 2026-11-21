ROUTES = []


def record_touch(tx, caller, touch: dict) -> dict:
    raise NotImplementedError("conflicts.record_touch is built in lane L5")


def hold_state(tx, caller, files=None) -> dict:
    raise NotImplementedError("conflicts.hold_state is built in lane L5")
