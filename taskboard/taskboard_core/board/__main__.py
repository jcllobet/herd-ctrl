import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from .server import serve

TOKEN_FILE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "herdctrl" / "board.json"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m taskboard_core.board",
                                     description="Serve a board that speaks the Board protocol, or sign in to one.")
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("serve", help="serve one board, with a local owner token")
    run.add_argument("--dir", type=Path, default=Path(".board"), help="where the board's SQLite file lives")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=4100)
    run.add_argument("--mount", default="/api/board", help="the path the protocol is served under")
    run.add_argument("--origin", help="the public origin, such as https://herdctrl.com")
    run.add_argument("--token-file", type=Path, help="write an owner token here the first time")
    run.add_argument("--handle", help="the owner token's handle")
    hosted = commands.add_parser("serve-hosted", help="serve herdctrl: GitHub sign-in, a channel per repository")
    hosted.add_argument("--dir", type=Path, required=True)
    hosted.add_argument("--host", default="0.0.0.0")
    hosted.add_argument("--port", type=int, default=int(os.environ.get("PORT", "4100")))
    copy = commands.add_parser("import", help="copy an old taskboard SQLite queue into a channel")
    copy.add_argument("old", type=Path, help="the old taskboard SQLite file, read only")
    copy.add_argument("--dir", type=Path, default=Path(".board"))
    copy.add_argument("--channel", required=True, help="where the tasks go, such as repo/acme/payments")
    copy.add_argument("--owner", required=True, help="the principal that owns them, such as github:user:123")
    copy.add_argument("--owner-handle", required=True)
    login = commands.add_parser("login", help="sign in to a hosted board with GitHub, for vb and agents")
    login.add_argument("--url", default=os.environ.get("BOARD_URL", "https://herdctrl.com"),
                       help="the board's site, such as https://herdctrl.com")
    work = commands.add_parser("work", help="poll the board for ready tasks and run Pi, Claude Code, or Codex")
    work.add_argument("--runtime", choices=("pi", "claude", "codex"), default="pi")
    work.add_argument("--profile", help="agent profile name (default: same as --runtime)")
    work.add_argument("--channel", default="repo/", help="channel or subtree to poll (default: repo/)")
    work.add_argument("--label", help="only claim tasks wearing key=value")
    work.add_argument("--pool", action="store_true", help="also claim unassigned ready tasks, not only assigned ones")
    work.add_argument("--once", action="store_true", help="claim and run at most one task, then exit")
    work.add_argument("--poll", type=float, default=4.0, help="seconds between polls when idle")
    work.add_argument("--config", type=Path, help="board credentials JSON (default: ~/.config/herdctrl/board.json)")
    work.add_argument("--workspace-map", type=Path, help="channel->path JSON (auto-discovers ~/Code if absent)")
    args = parser.parse_args(argv)
    if args.action == "import":
        return run_import(args)
    if args.action == "serve-hosted":
        return run_hosted(args)
    if args.action == "login":
        return run_login(args)
    if args.action == "work":
        return run_work(args)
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


def run_hosted(args) -> None:
    """Serve herdctrl from its environment: TASKBOARD_ORIGIN, TASKBOARD_CLIENT_ID and _SECRET, TASKBOARD_OWNERS,
    TASKBOARD_IMPORT_FROM with TASKBOARD_LEGACY_REPO_ID to bring over the old queues once, and SLACK_BOT_TOKEN,
    SLACK_SIGNING_SECRET and HERDCTRL_SLACK_MIRRORS ({"#slack-channel": "board/channel"}) to mirror Slack."""
    from ..github import GitHubApp
    from .board import Board
    from .hosted import repo_channel, serve_hosted
    from .log import Log
    from .migrate import import_hosted
    from .tasks import Tasks

    env = os.environ
    github = GitHubApp(env.get("TASKBOARD_APP_SLUG", "herd-ctrl"), env["TASKBOARD_CLIENT_ID"], env["TASKBOARD_CLIENT_SECRET"])
    owners = [o.strip() for o in env.get("TASKBOARD_OWNERS", "").split(",") if o.strip()]
    old = env.get("TASKBOARD_IMPORT_FROM")
    if old:
        board = Board(Log(args.dir / "board.sqlite3"), "")
        done = import_hosted(Path(old), int(env.get("TASKBOARD_LEGACY_REPO_ID") or 0), Tasks(board), repo_channel)
        for channel, count in done.items():
            print(f"imported {count} tasks into {channel}", flush=True)
    slack = None
    if env.get("SLACK_BOT_TOKEN") and env.get("SLACK_SIGNING_SECRET") and (
            env.get("HERDCTRL_SLACK_MIRRORS") or env.get("HERDCTRL_SLACK_AUTO_PREFIX")):
        slack = {"token": env["SLACK_BOT_TOKEN"], "secret": env["SLACK_SIGNING_SECRET"],
                 "mirrors": json.loads(env["HERDCTRL_SLACK_MIRRORS"]) if env.get("HERDCTRL_SLACK_MIRRORS") else {},
                 "join": env.get("HERDCTRL_SLACK_JOIN", "1") != "0",
                 "auto_prefix": env.get("HERDCTRL_SLACK_AUTO_PREFIX"),
                 "invite_users": [u.strip() for u in env.get("HERDCTRL_SLACK_INVITE_USERS", "").split(",") if u.strip()]}
    github_sync = None
    if env.get("GITHUB_WEBHOOK_SECRET") and env.get("HERDCTRL_GITHUB_MIRRORS") and (
            env.get("GITHUB_SYNC_TOKEN") or (env.get("GITHUB_APP_ID") and env.get("GITHUB_PRIVATE_KEY") and env.get("GITHUB_INSTALLATION_ID"))):
        github_sync = {"token": env.get("GITHUB_SYNC_TOKEN"), "app_id": env.get("GITHUB_APP_ID"),
                       "private_key": env.get("GITHUB_PRIVATE_KEY"),
                       "installation_id": int(env["GITHUB_INSTALLATION_ID"]) if env.get("GITHUB_INSTALLATION_ID") else None,
                       "secret": env["GITHUB_WEBHOOK_SECRET"], "repos": json.loads(env["HERDCTRL_GITHUB_MIRRORS"]),
                       "bot_user_id": int(env["GITHUB_BOT_USER_ID"]) if env.get("GITHUB_BOT_USER_ID") else None}
    linear_sync = None
    if env.get("LINEAR_WEBHOOK_SECRET") and env.get("HERDCTRL_LINEAR_MIRRORS") and (
            env.get("LINEAR_API_KEY") or (env.get("LINEAR_CLIENT_ID") and env.get("LINEAR_CLIENT_SECRET"))):
        linear_sync = {"token": env.get("LINEAR_API_KEY"), "client_id": env.get("LINEAR_CLIENT_ID"),
                       "client_secret": env.get("LINEAR_CLIENT_SECRET"), "secret": env["LINEAR_WEBHOOK_SECRET"],
                       "teams": json.loads(env["HERDCTRL_LINEAR_MIRRORS"])}
    print(f"serving herdctrl at {env['TASKBOARD_ORIGIN']}, its log in {args.dir}", flush=True)
    serve_hosted(args.dir, args.host, args.port, env["TASKBOARD_ORIGIN"].rstrip("/"), github, owners,
                 slack=slack, github_sync=github_sync, linear_sync=linear_sync,
                 owner_token=env.get("HERDCTRL_OWNER_TOKEN"))


def post(url: str, body: dict) -> tuple:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def run_login(args) -> None:
    """GitHub's device login against the site, then a token for this person saved where only they read it."""
    site = args.url.rstrip("/").removesuffix("/api/board")
    status, device = post(site + "/auth/device", {})
    if status != 200:
        raise SystemExit(f"login failed: {device.get('error', {}).get('message', status)}")
    print(f"Open {device['verification_uri']} and enter {device['user_code']}", flush=True)
    deadline = time.time() + device.get("expires_in", 900)
    while time.time() < deadline:
        time.sleep(device.get("interval", 5))
        status, answer = post(site + "/auth/login", {"device_code": device["device_code"]})
        if status == 200:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(json.dumps(answer))
            TOKEN_FILE.chmod(0o600)
            print(f"Signed in as {answer['login']}. Your channels: {', '.join(answer['channels']) or 'none yet'}")
            print(f"export BOARD_URL={answer['url']}")
            print(f"export BOARD_TOKEN=$(python3 -c \"import json;print(json.load(open('{TOKEN_FILE}'))['token'])\")")
            return
        if status != 428:
            raise SystemExit(f"login failed: {answer.get('error', {}).get('message', status)}")
    raise SystemExit("login timed out: run it again")


def run_work(args) -> None:
    from .worker import BoardClient, BoardWorker, DEFAULT_CONFIG, DEFAULT_MAP, discover_checkouts

    cfg_path = args.config or DEFAULT_CONFIG
    if not cfg_path.is_file():
        raise SystemExit(f"no board credentials at {cfg_path}; run login first")
    cfg = json.loads(cfg_path.read_text())
    map_path = args.workspace_map or DEFAULT_MAP
    if map_path.is_file():
        workspaces = json.loads(map_path.read_text())
    else:
        workspaces = discover_checkouts([Path.home() / "pastor-ai", Path.home() / "Code"])
    client = BoardClient(cfg["url"], cfg["token"], args.profile or args.runtime)
    worker = BoardWorker(client, args.runtime, workspaces, channel=args.channel,
                         only_assigned=not args.pool, label=args.label)
    worker.serve(once=args.once, poll_s=args.poll)


if __name__ == "__main__":
    main()
