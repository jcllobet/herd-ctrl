ROUTES = []


def deliver_wakes(db) -> None:
    raise NotImplementedError("webhooks.deliver_wakes is built in lane L9")


def sign(secret: str, timestamp_ms: int, body: bytes) -> str:
    raise NotImplementedError("webhooks.sign is built in lane L9")
