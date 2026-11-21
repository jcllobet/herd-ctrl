ROUTES = []


def open_thread(tx, *, space: str, app: str, topic: str, opened_by: str, parties, observers=()) -> dict:
    raise NotImplementedError("threads.open_thread is built in lane L1")


def join(tx, *, thread: str, agent: str, role: str) -> dict:
    raise NotImplementedError("threads.join is built in lane L1")


def thread_view(tx, thread: str) -> dict:
    raise NotImplementedError("threads.thread_view is built in lane L1")
