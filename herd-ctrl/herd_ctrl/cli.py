import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from .discovery import command_catalog
from .store import Board, BoardError


class HerdCtrlParser(argparse.ArgumentParser):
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
    parser = HerdCtrlParser(prog="herd-ctrl", description="A SQLite task queue for agents.")
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--db", help="local SQLite path (default: HERD_CTRL_DB or .herd-ctrl.sqlite3)")
    storage.add_argument("--url", help="remote board URL (default: HERD_CTRL_URL)")
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="write machine-readable output")
    parser.add_argument("--json", action="store_true", help="write machine-readable output")
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text, parents=[output])

    add = command("add", "create a task")
    add.add_argument("instruction")
    add.add_argument("--needs", type=int, nargs="+", action="extend", default=[], metavar="ID")
    listing = command("list", "list tasks in creation order")
    filters = listing.add_mutually_exclusive_group()
    filters.add_argument("--ready", action="store_true")
    filters.add_argument("--waiting", action="store_true", default=argparse.SUPPRESS,
                         help="show tasks awaiting a human answer")
    claim = command("claim", "claim the oldest ready task")
    claim.add_argument("--worker", required=True)
    renew = command("renew", "extend a live lease")
    for sub in (claim, renew):
        sub.add_argument("--lease", type=int, default=300, metavar="SECONDS")
    note = command("note", "append a progress note")
    ask = command("ask", "release a claimed task and request human input")
    ask.add_argument("--session", help="notify this named AI session (default: board Slack webhook)")
    answer = command("answer", "answer a pending request and return its task to the queue")
    answer.add_argument("request", type=int, metavar="REQUEST_ID", help="request ID from ask or list --waiting")
    answer.add_argument("--author", default="operator", help="display name for the answer")
    done = command("done", "complete a claimed task")
    fail = command("fail", "record a claimed task failure")
    for sub in (renew, note, ask, done, fail, command("show", "inspect a task and its notes"),
                command("reopen", "return a finished task to the queue")):
        sub.add_argument("task", type=int, metavar="ID")
    for sub in (renew, note, ask, done, fail):
        sub.set_defaults(requires_claim=sub is not note)
        sub.add_argument("--claim", help="worker claim token (default: HERD_CTRL_CLAIM)")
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
    note.add_argument("--author", default="operator", help="display name for an unclaimed note")
    command("commands", "list commands and their arguments")
    listener = command("listen", "forward a named session's questions to an existing T3 thread")
    listener.add_argument("--session", required=True, help="session name used by ask --session")
    listener.add_argument("--thread", help="local T3 thread ID (default: T3CODE_THREAD_ID)")
    serve = command("serve", "serve a local database to authenticated HTTP clients")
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


def setting(name):
    """Read the herd-ctrl setting, falling back to the old name only when unset."""
    return os.environ.get(f"HERD_CTRL_{name}", os.environ.get(f"TASKBOARD_{name}"))


def default_database():
    """Reuse an existing local board when the renamed default file does not yet exist."""
    current = Path(".herd-ctrl.sqlite3")
    legacy = Path(".taskboard.sqlite3")
    return legacy if legacy.is_file() and not current.exists() else current


def board_token():
    token = setting("TOKEN")
    if not token or not token.isascii() or not token.isprintable():
        raise BoardError("invalid_input", "set HERD_CTRL_TOKEN to a nonempty printable ASCII secret")
    return token


def timestamp(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat(timespec="seconds")


def display(task):
    state = task["state"]
    if task.get("ready") and state == "running":
        state = "ready, previous lease expired"
    line = f"#{task['id']} [{state}] {task['instruction']}"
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
        lines.append(f"{timestamp(note['at_ms'])}  {note['author']}{kind}: {note['text']}")
    return "\n".join(lines)


def main(argv=None):
    """Run the CLI with argv, defaulting to sys.argv[1:], and print its output.

    An explicit --db selects a local board even when HERD_CTRL_URL is set.
    Return 0 on success, 1 on a handled error, or 130 on interruption during
    dispatch. Argument parsing uses argparse's normal SystemExit behavior.
    """
    parser = make_parser()
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    as_json = args.pop("json")
    db = args.pop("db")
    url = args.pop("url") or (None if db else setting("URL"))
    try:
        if action == "commands":
            if as_json:
                print(json.dumps(command_catalog(parser)))
            else:
                parser.print_help()
            return 0
        requires_claim = args.pop("requires_claim", False)
        if "claim" in args and args["claim"] is None:
            args["claim"] = setting("CLAIM")
        if requires_claim and not args["claim"]:
            raise BoardError("invalid_input", "supply --claim or set HERD_CTRL_CLAIM",
                             "Use the claim token returned when this worker acquired the task.")
        field = args.pop("body_field", None)
        if field:
            path = args.pop("input_file")
            if path is not None:
                args[field] = read_input(path)
        board = Board(db or setting("DB") or default_database())

        def operation(name, **params):
            if url:
                from .remote import call_remote
                return call_remote(url, board_token(), name, params)
            return getattr(board, name)(**params)

        if action == "serve":
            from .remote import create_server
            if url:
                raise BoardError("invalid_input", "serve requires a local database; use --db PATH")
            token = board_token()
            with board.connection():
                pass
            webhook = setting("SLACK_WEBHOOK_URL")
            with create_server(board, args["bind"], args["port"], token) as server:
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
            listen(args["session"], args["thread"] or os.environ.get("T3CODE_THREAD_ID"), operation, command)
            return 0
        value = operation(action, **args)
        print(json.dumps(value, ensure_ascii=False) if as_json else human_output(value))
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
