import argparse
import json
import os
import signal
import threading
from typing import List

from local.daemon.client import (COMMANDS, DEFAULT_PORT, KEY_HEADER, ensure_key, key_file, read_key, remove_pidfile,
                                 write_pidfile)
from local.daemon.hooks import HOOKS
from contract.platform import PastorError, load_config

__all__ = ["HOOKS", "KEY_HEADER", "ensure_key", "key_file", "read_key", "run_daemon"]


def run_daemon(argv) -> int:
    if argv and argv[0] in COMMANDS:
        return COMMANDS[argv[0]](list(argv[1:]))
    return _serve(list(argv))


def _owner_token(owner: str, token_file: str) -> str:
    if token_file:
        try:
            with open(token_file, encoding="utf-8") as file:
                return json.load(file)[owner]["owner"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PastorError("invalid_input", f"{token_file} has no owner token for {owner}",
                              "Pass the file pastor serve --bootstrap-owner-tokens wrote, or set PASTOR_TOKEN.") from exc
    token = os.environ.get("PASTOR_TOKEN", "")
    if not token:
        raise PastorError("invalid_input", "no owner token", "Pass --token-file FILE, or set PASTOR_TOKEN.")
    return token


def _serve(argv: List[str]) -> int:
    config = load_config()
    parser = argparse.ArgumentParser(prog="pastor daemon", description="Run this laptop's Pastor daemon.")
    parser.add_argument("--hub", default=config.hub_url, help="hub URL (PASTOR_HUB_URL)")
    parser.add_argument("--owner", default=os.environ.get("PASTOR_OWNER", ""), help="whose daemon this is (PASTOR_OWNER)")
    parser.add_argument("--token-file", default="", help="owner tokens file from pastor serve; else PASTOR_TOKEN")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PASTOR_DAEMON_PORT") or DEFAULT_PORT))
    parser.add_argument("--linger-s", type=float, default=30.0, help="how long a Codex turn end waits for a message")
    parser.add_argument("--space", default=os.environ.get("PASTOR_SPACE") or None,
                        help="space for every session, instead of each project's git remote")
    args = parser.parse_args(argv)
    if not args.hub or not args.owner:
        raise PastorError("invalid_input", "the daemon needs --hub and --owner",
                          "Run pastor daemon --hub https://... --owner jesus, or set PASTOR_HUB_URL and PASTOR_OWNER.")
    from local.daemon.runtime import Daemon
    from local.daemon.server import DaemonServer, watchdog

    daemon = Daemon(args.owner, _owner_token(args.owner, args.token_file), args.hub, config.home,
                    linger_s=args.linger_s, space=args.space)
    try:
        server = DaemonServer(daemon, args.port)
    except OSError as exc:
        raise PastorError("invalid_input", f"cannot listen on 127.0.0.1:{args.port}: {exc.strerror}",
                          "Another daemon may be running: pastor status, or pick another --port.") from exc
    write_pidfile(config.home, server.url, args.owner)

    def stop(*_) -> None:
        daemon.stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    daemon.start()
    threading.Thread(target=watchdog, args=(server, daemon.stop), name="pastor-watchdog", daemon=True).start()
    print(f"ready {server.url} owner={args.owner} hub={daemon.hub.url}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        daemon.close()
        server.server_close()
        remove_pidfile(config.home)
    return 0
