import argparse
from pathlib import Path

from .server import serve


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m taskboard_core.board",
                                     description="Serve a board that speaks the Board protocol.")
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("serve", help="serve one board")
    run.add_argument("--dir", type=Path, default=Path(".board"), help="where the board's SQLite file lives")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=4100)
    run.add_argument("--mount", default="/api/board", help="the path the protocol is served under")
    run.add_argument("--origin", help="the public origin, such as https://herdctrl.dev")
    run.add_argument("--token-file", type=Path, help="write an owner token here the first time")
    run.add_argument("--handle", help="the owner token's handle")
    copy = commands.add_parser("import", help="copy an old taskboard SQLite queue into a channel")
    copy.add_argument("old", type=Path, help="the old taskboard SQLite file, read only")
    copy.add_argument("--dir", type=Path, default=Path(".board"))
    copy.add_argument("--channel", required=True, help="where the tasks go, such as repo/acme/payments")
    copy.add_argument("--owner", required=True, help="the principal that owns them, such as github:user:123")
    copy.add_argument("--owner-handle", required=True)
    args = parser.parse_args(argv)
    if args.action == "import":
        return run_import(args)
    serve(args.dir, args.host, args.port, args.mount, args.origin, args.token_file, args.handle)


def run_import(args) -> None:
    from .access import FULL
    from .board import Board, Caller
    from .log import Log
    from .migrate import import_taskboard
    from .tasks import Tasks

    board = Board(Log(args.dir / "board.sqlite3"), "")
    owner = Caller(args.owner, "person", args.owner_handle, args.owner_handle, FULL)
    mapped = import_taskboard(args.old, Tasks(board), args.channel, owner)
    print(f"imported {len(mapped)} tasks into {args.channel}")


if __name__ == "__main__":
    main()
