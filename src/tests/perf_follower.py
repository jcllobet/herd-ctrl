import argparse
import os
import sys
import tempfile
import threading
import time
from typing import List, Optional

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

from boardlink import Board, encode_mention
from contract.platform import now_ms
from hub import board as follower
from hub import delivery, network, registry
from hub.db import open_db, transaction
from tests.board_serve import RealBoard, SKIP_MESSAGE, board_cli

SPACE = "github.com/acme/payments"
JESUS, JAN = "jesus/claude", "jan/claude"


def percentile(values: List[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


def run(port: int, seconds: float, rate: float) -> int:
    with RealBoard(port=port) as real, tempfile.TemporaryDirectory() as folder:
        db = open_db(os.path.join(folder, "hub.sqlite3"))
        db.board = Board.from_token_file(real.url, real.token_file)
        poster = Board.from_token_file(real.url, real.token_file)
        with transaction(db) as tx:
            tokens = {}
            for login, agent in (("jesus", JESUS), ("jan", JAN)):
                registry.register_agent(tx, {"agent": login, "owner": login, "kind": "human"}, "owner")
                network.found(tx, login)
                tokens[agent] = registry.register_agent(tx, {"agent": agent, "owner": login, "space": SPACE,
                                                             "kind": "local_harness"}, "agent")
            thread = delivery.open_thread(tx, space=SPACE, app="chat", topic="perf", opened_by=JESUS,
                                          parties=[JESUS, JAN])
            registry.board_profile(tx, JAN)
            jesus = registry.board_profile(tx, JESUS)
        poster.post(re=thread["board_root"], text="perf start", profile=jesus)
        mention = encode_mention(poster.me(profile=jesus)["actor"])
        follower.follow_step(db)
        stop = threading.Event()
        loop = threading.Thread(target=follower.follow, args=(db, stop, 5.0), daemon=True)
        loop.start()
        read = {}

        def read_inbox():
            after = 0
            while not stop.wait(0.05):
                with transaction(db) as tx:
                    for entry in delivery.inbox(tx, registry.authenticate(tx, tokens[JESUS]), after_seq=after):
                        read.setdefault(entry["id"][len("b_"):], now_ms())
                        after = max(after, entry["seq"])

        reader = threading.Thread(target=read_inbox, daemon=True)
        reader.start()
        posted = {}
        every = 1.0 / rate
        began = time.monotonic()
        sent = 0
        while time.monotonic() - began < seconds:
            due = began + sent * every
            pause = due - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            message = poster.post(re=thread["board_root"], text=f"{mention} perf {sent}", profile="jan-claude")
            posted[message["id"]] = now_ms()
            sent += 1
        took = time.monotonic() - began
        deadline = time.monotonic() + 10
        stored = {}
        while time.monotonic() < deadline and len(stored) < len(posted):
            with transaction(db, write=False) as tx:
                stored = {row["board_id"]: row["sent_ms"] for row in tx.execute(
                    "SELECT board_id, sent_ms FROM messages WHERE board_id IS NOT NULL")}
            time.sleep(0.2)
        while time.monotonic() < deadline and len(read) < len(posted):
            time.sleep(0.2)
        stop.set()
        loop.join(timeout=10)
        reader.join(timeout=10)
        with transaction(db, write=False) as tx:
            receipts = tx.execute("SELECT count(*) FROM receipts r JOIN messages m ON m.id = r.message "
                                  "WHERE m.board_id IS NOT NULL").fetchone()[0]
        lags = [stored[i] - at for i, at in posted.items() if i in stored]
        inbox = [read[i] - at for i, at in posted.items() if i in read]
        missing = len(posted) - len(lags)
        p50, p95, worst = (percentile(lags, 0.5), percentile(lags, 0.95), max(lags)) if lags else (0, 0, 0)
        i50, i95, iworst = (percentile(inbox, 0.5), percentile(inbox, 0.95), max(inbox)) if inbox else (0, 0, 0)
        print(f"posted {len(posted)} messages in {took:.0f} s ({len(posted) / took:.1f}/s); followed {len(lags)}, "
              f"missing {missing}, receipts {receipts}, read from the inbox {len(inbox)}")
        print(f"Board post to stored in the hub, ms: p50 {p50}, p95 {p95}, max {worst}")
        print(f"Board post to read from the recipient's inbox (polled every 50 ms), ms: p50 {i50}, p95 {i95}, "
              f"max {iworst}")
        ok = missing == 0 and len(inbox) == len(posted) and p95 < 1000 and i95 < 1000 and receipts == len(lags)
        print(f"{'PASS' if ok else 'FAIL'} follower lag and inbox lag p95 under 1 s at {rate:g} messages a second "
              f"for {seconds:g} s")
        return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Follower lag against a real local board serve.")
    parser.add_argument("--port", type=int, default=8811, help="port for board serve, in 8810-8819")
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--rate", type=float, default=10)
    args = parser.parse_args(argv)
    if board_cli() is None:
        print(f"FAIL setup: {SKIP_MESSAGE}")
        return 1
    return run(args.port, args.seconds, args.rate)


if __name__ == "__main__":
    sys.exit(main())
