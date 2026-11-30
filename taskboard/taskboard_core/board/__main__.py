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
    args = parser.parse_args(argv)
    serve(args.dir, args.host, args.port, args.mount, args.origin, args.token_file, args.handle)


if __name__ == "__main__":
    main()
