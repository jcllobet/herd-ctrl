import argparse
import json
import os
import signal
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from .discovery import command_catalog
from .native import COMMANDS, work
from .store import ACTOR_TYPES, Board, BoardError


class TaskboardParser(argparse.ArgumentParser):
    def _match_arguments_partial(self, actions, pattern):
        """Return argument counts for the positional actions matched in this pass.

        argparse encodes the remaining tokens in pattern, with 'O' marking an
        option. If an option comes next, drop trailing zero counts so optional
        positionals can still consume tokens after that option.
        """
        counts = super()._match_arguments_partial(actions, pattern)
        if pattern[sum(counts):].startswith("O"):
            while counts and counts[-1] == 0:
                counts.pop()
        return counts


def make_parser():
    parser = TaskboardParser(prog="taskboard", description="A SQLite task queue for agents.")
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--db", help="local SQLite path (default: TASKBOARD_DB or .taskboard.sqlite3)")
    storage.add_argument("--url", help="remote board URL (default: TASKBOARD_URL)")
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="write machine-readable output")
    parser.add_argument("--json", action="store_true", help="write machine-readable output")
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text, parents=[output])

    add = command("add", "create a task")
    add.add_argument("instruction")
    add.add_argument("--key", default=argparse.SUPPRESS, help="stable creation key for retries")
    add.add_argument("--needs", type=int, nargs="+", action="extend", default=[], metavar="ID")
    add.add_argument("--to", dest="target", default=argparse.SUPPRESS, help="reserve this task for a named worker")
    listing = command("list", "list tasks in creation order")
    filters = listing.add_mutually_exclusive_group()
    filters.add_argument("--ready", action="store_true")
    filters.add_argument("--waiting", action="store_true", default=argparse.SUPPRESS,
                         help="show tasks awaiting a human answer")
    claim = command("claim", "claim the oldest ready task")
    claim.add_argument("--worker", required=True)
    claim.add_argument("--task", type=int, default=argparse.SUPPRESS, metavar="ID",
                       help="claim only this task if it is eligible")
    claim.add_argument("--addressed-only", action="store_true", default=argparse.SUPPRESS,
                       help="claim only tasks assigned to this worker and include their history")
    claim.add_argument("--wake", type=int, default=argparse.SUPPRESS, help="claim only this shepherd wake ID")
    renew = command("renew", "extend a live lease")
    for sub in (claim, renew):
        sub.add_argument("--lease", type=int, default=300, metavar="SECONDS")
    note = command("note", "append a progress note")
    ask = command("ask", "release a claimed task and request human input")
    ask.add_argument("--session", help="notify this named AI session (default: board Slack webhook)")
    answer = command("answer", "answer a pending request and return its task to the queue")
    answer.add_argument("request", type=int, metavar="REQUEST_ID", help="request ID from ask or list --waiting")
    answer.add_argument("--via", choices=("cli", "t3"), default="cli", help="where the reply was submitted")
    done = command("done", "complete a claimed task")
    fail = command("fail", "record a claimed task failure")
    reopen = command("reopen", "return a finished task to the queue")
    for sub in (renew, note, ask, done, fail, reopen, command("show", "inspect a task and its notes")):
        sub.add_argument("task", type=int, metavar="ID")
    for sub in (renew, note, ask, done, fail):
        sub.set_defaults(requires_claim=sub is not note)
        sub.add_argument("--claim", help="worker claim token (default: TASKBOARD_CLAIM)")
    for sub, field, file_flag in ((note, "text", "--file"), (ask, "question", "--file"),
                                  (answer, "text", "--file"), (done, "result", "--result-file"),
                                  (fail, "reason", "--reason-file")):
        sub.set_defaults(body_field=field)
        body = sub.add_mutually_exclusive_group(required=True)
        if sub in (note, ask, answer):
            body.add_argument(field, nargs="?")
        else:
            body.add_argument("--" + field)
        body.add_argument(file_flag, dest="input_file", metavar="PATH",
                          help="read UTF-8 text from a local file or use - for stdin")
    for sub in (note, answer, reopen):
        sub.add_argument("--as", dest="actor_type", choices=ACTOR_TYPES, help="required unless using a worker claim")
        sub.add_argument("--name", "--author", dest="author", help="actor name (required for an unclaimed agent or automation)")
    for sub in (claim, ask, done, fail, note, reopen):
        sub.set_defaults(via="cli")
    command("commands", "list commands and their arguments")
    login = command("login", "authorize a repository board through GitHub")
    login.add_argument("repo", metavar="OWNER/REPO")
    login.add_argument("--name", default="", help="worker name (omit for a person)")
    login.add_argument("--as", dest="kind", choices=("human", "agent", "automation", "bridge"))
    command("logout", "revoke this repository board session")
    listener = command("listen", "forward work or human questions to an existing T3 thread")
    route = listener.add_mutually_exclusive_group(required=True)
    route.add_argument("--agent", help="forward work addressed to this agent")
    route.add_argument("--session", help="session name used by ask --session")
    listener.add_argument("--thread", help="local T3 thread ID (default: T3CODE_THREAD_ID)")
    worker = command("work", "launch native agents for this worker's addressed tasks")
    worker.add_argument("--agent", required=True, help="worker name used by add --to")
    worker.add_argument("--runtime", required=True, choices=tuple(COMMANDS))
    worker.add_argument("--cwd", default=".", help="checkout used by the native agent")
    worker.add_argument("--once", action="store_true", help="claim at most one ready task addressed to this worker and exit")
    serve = command("serve", "serve a local database to authenticated HTTP clients")
    serve.add_argument("--repo-auth", action="store_true", help="require repo-scoped GitHub sessions")
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8100)
    return parser


def read_input(path):
    """Return UTF-8 text from path, or from stdin for '-', preserving line endings."""
    try:
        data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        source = "stdin" if path == "-" else path
        raise BoardError("invalid_input", f"cannot read {source} as UTF-8: {exc}") from exc


def board_token():
    token = os.environ.get("TASKBOARD_TOKEN")
    if not token or not token.isascii() or not token.isprintable():
        raise BoardError("invalid_input", "set TASKBOARD_TOKEN to a nonempty printable ASCII secret")
    return token


def timestamp(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat(timespec="seconds")


def display(task):
    state = task["state"]
    if task.get("ready") and state == "running":
        state = "ready, previous lease expired"
    line = f"#{task['id']} [{state}] {task['instruction']}"
    if task.get("target"):
        line += f"  → {task['target']}"
    if task.get("worker"):
        line += f"  ({task['worker']}, lease until {timestamp(task['deadline_ms'])})"
    if task.get("request"):
        request = task["request"]
        line += f"\n  Request {request['id']} from {request['worker']} via {request['destination']}: {request['question']}"
    return line


def human_output(value):
    if value is None:
        return "No ready task."
    if isinstance(value, list):
        return "\n".join(display(row) for row in value) or "No matching tasks."
    lines = [display(value)]
    wake = value.get("wake")
    if wake:
        for field, label in (("queued_ms", "queued"), ("delivered_ms", "delivered to worker"),
                             ("claimed_ms", "claimed")):
            if wake[field] is not None:
                lines.append(f"Wake {wake['id']} {label}: {timestamp(wake[field])}")
    if value.get("claim"):
        lines.append(f"Claim: {value['claim']}")
    if "ready" in value:
        lines.append(f"Ready to claim: {'yes' if value['ready'] else 'no'}")
    if value.get("result"):
        lines.append(value["result"])
    for dependency in value.get("needs", []):
        lines.append(f"Needs {display(dependency)}")
    for note in value.get("notes", []):
        kind = f" [{note['kind']} {note['request_id']}]" if "kind" in note else ""
        actor = note.get("actor_type", "unspecified")
        via = f" via {note['via']}" if note.get("via") else ""
        lines.append(f"{timestamp(note['at_ms'])}  {note['author']} ({actor}{via}){kind}: {note['text']}")
    return "\n".join(lines)


def main(argv=None):
    """Run the CLI with argv, defaulting to sys.argv[1:], and print its output.

    An explicit --db selects a local board even when TASKBOARD_URL is set.
    Return 0 on success, 1 on a handled error, or 130 on interruption during
    dispatch. Argument parsing uses argparse's normal SystemExit behavior.
    """
    parser = make_parser()
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    as_json = args.pop("json")
    db = args.pop("db")
    url = args.pop("url") or (None if db else os.environ.get("TASKBOARD_URL"))
    try:
        if action == "commands":
            if as_json:
                print(json.dumps(command_catalog(parser)))
            else:
                parser.print_help()
            return 0
        from . import session
        if action == "login":
            issued = session.login(url or "https://pastor-taskboard.onrender.com", args["repo"], args["name"],
                                   args["kind"] or ("agent" if args["name"] else "human"))
            print(json.dumps(issued) if as_json else f"Signed in as {issued['login']} · {issued['url']}")
            return 0
        if action == "logout":
            session.logout()
            return 0
        if not url and not db and not os.environ.get("TASKBOARD_DB") and action != "serve" and session.location().is_file():
            url = session.read()["url"]
        requires_claim = args.pop("requires_claim", False)
        if "claim" in args and args["claim"] is None:
            args["claim"] = os.environ.get("TASKBOARD_CLAIM")
        if requires_claim and not args["claim"]:
            raise BoardError("invalid_input", "supply --claim or set TASKBOARD_CLAIM",
                             "Use the claim token returned when this worker acquired the task.")
        field = args.pop("body_field", None)
        if field:
            path = args.pop("input_file")
            if path is not None:
                args[field] = read_input(path)
        board = Board(db or os.environ.get("TASKBOARD_DB") or ".taskboard.sqlite3")

        def operation(name, **params):
            if url:
                from .remote import call_remote
                if os.environ.get("TASKBOARD_TOKEN"):
                    return call_remote(url, board_token(), name, params)
                endpoint, token = session.credential(url)
                return call_remote(endpoint, token, name, params)
            return getattr(board, name)(**params)

        if action == "serve":
            from .remote import create_server
            if url:
                raise BoardError("invalid_input", "serve requires a local database; use --db PATH")
            if args["repo_auth"] or os.environ.get("TASKBOARD_ORIGIN"):
                try:
                    from .hosted import RepositoryBoards
                except ModuleNotFoundError as exc:
                    if exc.name != "jwt":
                        raise
                    raise BoardError("invalid_input", 'install the hosted dependencies with pip install ".[hosted]"') from exc
                hosted = RepositoryBoards.configured(board.db)
                with create_server(None, args["bind"], args["port"], hosted=hosted) as server, hosted.maintenance():
                    print(f"http://{server.server_address[0]}:{server.server_address[1]}", flush=True)
                    server.serve_forever()
                return 0
            token = board_token()
            with board.connection():
                pass
            webhook = os.environ.get("TASKBOARD_SLACK_WEBHOOK_URL")
            from .shepherd import running_shepherd
            with create_server(board, args["bind"], args["port"], token) as server, running_shepherd(board):
                host, port = server.server_address
                print(f"http://{host}:{port}", flush=True)
                if webhook:
                    from .notifications import serve_with_slack
                    serve_with_slack(server, webhook, operation)
                else:
                    server.serve_forever()
            return 0

        if action == "listen":
            from .notifications import listen
            command = [sys.executable, str(Path(sys.argv[0]).resolve())]
            command += ["--url", url] if url else ["--db", str(Path(board.db).resolve())]
            listen(args["session"], args["thread"] or os.environ.get("T3CODE_THREAD_ID"), operation, command,
                   agent=args["agent"])
            return 0
        if action == "work":
            previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
            try:
                value = work(operation, **args)
            finally:
                signal.signal(signal.SIGTERM, previous)
        else:
            value = operation(action, **args)
        print(json.dumps(value, ensure_ascii=False) if as_json else human_output(value))
        if action == "work" and value and value["state"] == "failed":
            return 1
        return 0
    except (BoardError, sqlite3.Error, OSError, OverflowError) as exc:
        error = exc if isinstance(exc, BoardError) else BoardError("system_error", str(exc))
        if as_json:
            message = json.dumps(error.as_dict())
        else:
            message = f"{error.code}: {error}"
            if error.hint:
                message += f"\n{error.hint}"
        print(message, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
