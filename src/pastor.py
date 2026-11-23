import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from contract.platform import PastorError, load_config


def serve(argv: List[str]) -> int:
    config = load_config()
    parser = argparse.ArgumentParser(prog="pastor serve", description="Run the Pastor hub.")
    parser.add_argument("--db", default=config.db, help="hub SQLite file (PASTOR_DB)")
    parser.add_argument("--bind", default=config.bind, help="address to listen on (PASTOR_BIND)")
    parser.add_argument("--port", type=int, default=config.port, help="port, 0 for a free one (PASTOR_PORT or PORT)")
    parser.add_argument("--bootstrap-owner-tokens", metavar="FILE",
                        help="write an owner and a frontend token for each of PASTOR_OWNERS to FILE, "
                             "keeping the tokens already there")
    parser.add_argument("--board-url", default=os.environ.get("PASTOR_BOARD_URL"),
                        help="the Board server that holds threads and tasks (PASTOR_BOARD_URL)")
    parser.add_argument("--board-token-file", default=os.environ.get("PASTOR_BOARD_TOKEN_FILE"),
                        help="a file with the hub's Board token (PASTOR_BOARD_TOKEN_FILE)")
    args = parser.parse_args(argv)
    from boardlink import Board
    from hub.api import create_server
    from hub.db import open_db

    if not args.board_url or not args.board_token_file:
        raise PastorError("invalid_input", "the hub needs a Board server for threads and tasks",
                          "Pass --board-url and --board-token-file, or set PASTOR_BOARD_URL and PASTOR_BOARD_TOKEN_FILE.")
    db = open_db(args.db)
    db.board = Board.from_token_file(args.board_url, args.board_token_file)
    if args.bootstrap_owner_tokens:
        _bootstrap_tokens(db, Path(args.bootstrap_owner_tokens), config.owners)
    try:
        server = create_server(db, args.bind, args.port)
    except OSError as exc:
        raise PastorError("invalid_input", f"cannot listen on {args.bind}:{args.port}: {exc.strerror}",
                          "Pick another --port, or stop the process that uses this one.") from exc
    host, port = server.server_address[:2]
    print(f"http://{host}:{port}", flush=True)
    server.start_ticker()
    server.start_follower()
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def _bootstrap_tokens(db, path: Path, owners: Tuple[str, ...]) -> None:
    from hub.db import transaction
    from hub.network import found
    from hub.registry import register_agent

    try:
        kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError as exc:
        raise PastorError("invalid_input", f"{path} is not a tokens file: {exc}",
                          "Delete it to issue new tokens, or point --bootstrap-owner-tokens elsewhere.") from exc
    tokens = {}
    with transaction(db) as tx:
        for owner in owners:
            mine = kept.get(owner, {})
            owner_card = {"agent": owner, "owner": owner, "kind": "human", "name": owner}
            frontend_card = {"agent": f"{owner}/frontend", "owner": owner, "kind": "human", "name": f"{owner}'s frontend"}
            tokens[owner] = {"owner": register_agent(tx, owner_card, "owner", mine.get("owner")),
                             "frontend": register_agent(tx, frontend_card, "frontend", mine.get("frontend"))}
            found(tx, owner)
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        json.dump(tokens, out, indent=1)
    os.replace(temporary, path)


def daemon(argv: List[str]) -> int:
    from local.daemon import run_daemon

    return run_daemon(argv)


def send(argv: List[str]) -> int:
    return daemon(["send", *argv])


def status(argv: List[str]) -> int:
    return daemon(["status", *argv])


def takeover(argv: List[str]) -> int:
    return daemon(["takeover", *argv])


def mcp(argv: List[str]) -> int:
    from local.mcp import serve_stdio

    return serve_stdio(argv)


def install(argv: List[str]) -> int:
    from local.install import install_claude, install_codex

    targets = {"claude": install_claude, "codex": install_codex}
    if not argv or argv[0] not in targets:
        raise PastorError("invalid_input", "install needs a target: claude or codex",
                          "Run pastor install claude --project DIR, or pastor install codex --project DIR.")
    return targets[argv[0]](argv[1:])


def pre_push(argv: List[str]) -> int:
    from local.guard.push import main as check_push

    return check_push(argv)


def codex(argv: List[str]) -> int:
    from local.codex import launch_codex

    return launch_codex(argv)


COMMANDS: Dict[str, Callable[[List[str]], int]] = {
    "serve": serve, "daemon": daemon, "send": send, "status": status, "mcp": mcp, "install": install, "codex": codex,
    "pre-push": pre_push, "takeover": takeover,
}
USAGE = f"usage: pastor {{{','.join(COMMANDS)}}} [options]"


def _print_error(error: PastorError) -> None:
    print(json.dumps(error.as_dict()), file=sys.stderr)


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["-h"], ["--help"], ["help"]):
        print(USAGE)
        return 0
    if not argv or argv[0] not in COMMANDS:
        _print_error(PastorError("invalid_input", f"unknown command {argv[0]!r}" if argv else "no command", USAGE))
        return 1
    name = argv[0]
    try:
        return COMMANDS[name](argv[1:])
    except NotImplementedError as exc:
        _print_error(PastorError("not_built", f"pastor {name} is not built yet", str(exc) or None))
        return 2
    except PastorError as exc:
        _print_error(exc)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
