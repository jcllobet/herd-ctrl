import sqlite3
import sys
from contextlib import contextmanager
from threading import Event, Thread


@contextmanager
def running_shepherd(board):
    """Watch a hosted board for ready work until its HTTP server exits."""
    stopped = Event()

    def watch():
        while not stopped.is_set():
            try:
                board.queue_wakes()
            except sqlite3.Error as exc:
                print(f"Shepherd could not queue work: {exc}", file=sys.stderr, flush=True)
            stopped.wait(3)

    watcher = Thread(name="taskboard-shepherd", target=watch)
    watcher.start()
    try:
        yield
    finally:
        stopped.set()
        watcher.join()
