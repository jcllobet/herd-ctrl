import argparse
import json
import os
import secrets
import signal
import sys
import time
import urllib.request
from typing import Any, List, Optional, Tuple
from urllib.error import HTTPError, URLError

from contract.platform import PastorError, load_config

DEFAULT_PORT = 8788
PIDFILE = "daemon.json"
KEY_FILE = "daemon.key"
KEY_HEADER = "X-Pastor-Key"


def key_file(home: str) -> str:
    return os.path.join(home, KEY_FILE)


def ensure_key(home: str) -> str:
    path = key_file(home)
    if not read_key(path):
        os.makedirs(home, mode=0o700, exist_ok=True)
        draft = f"{path}.{os.getpid()}.{secrets.token_hex(4)}"
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(f"{KEY_HEADER}: {secrets.token_hex(32)}\n")
        try:
            os.link(draft, path)
        except FileExistsError:
            pass
        finally:
            os.remove(draft)
    return read_key(path)


def read_key(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as file:
            name, _, value = file.read().partition(":")
    except OSError:
        return ""
    return value.strip() if name.strip() == KEY_HEADER else ""


def daemon_url(explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit.rstrip("/")
    if os.environ.get("PASTOR_DAEMON_URL"):
        return os.environ["PASTOR_DAEMON_URL"].rstrip("/")
    try:
        with open(os.path.join(load_config().home, PIDFILE), encoding="utf-8") as file:
            return json.load(file)["url"]
    except (OSError, ValueError, KeyError):
        return f"http://127.0.0.1:{DEFAULT_PORT}"


def write_pidfile(home: str, url: str, owner: str) -> None:
    os.makedirs(home, mode=0o700, exist_ok=True)
    with open(os.path.join(home, PIDFILE), "w", encoding="utf-8") as out:
        json.dump({"pid": os.getpid(), "url": url, "owner": owner}, out)


def remove_pidfile(home: str) -> None:
    path = os.path.join(home, PIDFILE)
    try:
        with open(path, encoding="utf-8") as file:
            mine = json.load(file).get("pid") == os.getpid()
        if mine:
            os.remove(path)
    except (OSError, ValueError):
        pass


def request(url: str, path: str, body: Any = None, timeout: float = 20.0) -> Tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json",
                                          KEY_HEADER: read_key(key_file(load_config().home))})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"null")
    except HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"null")
        except ValueError:
            return exc.code, None
        finally:
            exc.close()


def _down(url: str) -> PastorError:
    return PastorError("not_found", f"no Pastor daemon answers at {url}",
                       "Start it with pastor daemon --hub URL --owner NAME, or pass --daemon URL.")


def send(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="pastor send", description="Send a message as this laptop's owner.")
    parser.add_argument("--to", required=True, action="append",
                        help="an owner (jan), an agent (jan/claude-code#ab12cd34), or a thread (t_...)")
    parser.add_argument("--text", required=True)
    parser.add_argument("--act")
    parser.add_argument("--urgency", choices=("interrupt", "normal", "low"))
    parser.add_argument("--in-reply-to")
    parser.add_argument("--thread")
    parser.add_argument("--daemon", help="daemon URL")
    args = parser.parse_args(argv)
    arguments = {"to": args.to[0] if len(args.to) == 1 else args.to, "text": args.text}
    for name in ("act", "urgency", "in_reply_to", "thread"):
        if getattr(args, name):
            arguments[name] = getattr(args, name)
    url = daemon_url(args.daemon)
    try:
        status, body = request(url, "/local/pastor_send",
                               {"caller": {"terminal": True, "cwd": os.getcwd()}, "arguments": arguments})
    except (URLError, OSError):
        raise _down(url) from None
    print(json.dumps(body, ensure_ascii=False))
    return 0 if status < 300 else 1


def status(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="pastor status", description="Show this laptop's daemon and sessions.")
    parser.add_argument("--daemon", help="daemon URL")
    args = parser.parse_args(argv)
    url = daemon_url(args.daemon)
    try:
        code, body = request(url, "/status", timeout=3)
    except (URLError, OSError):
        raise _down(url) from None
    print(json.dumps(body, ensure_ascii=False, indent=1))
    return 0 if code < 300 else 1


def stop(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="pastor daemon stop", description="Stop this laptop's daemon.")
    parser.add_argument("--daemon", help="daemon URL")
    args = parser.parse_args(argv)
    url = daemon_url(args.daemon)
    try:
        _, body = request(url, "/status", timeout=3)
    except (URLError, OSError):
        print(json.dumps({"stopped": None, "note": f"no daemon answers at {url}"}))
        return 0
    pid = body.get("pid") if isinstance(body, dict) else None
    if not isinstance(pid, int):
        raise PastorError("invalid_state", f"the daemon at {url} did not say its pid", "Stop it from its terminal.")
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        try:
            request(url, "/status", timeout=0.5)
        except (URLError, OSError):
            print(json.dumps({"stopped": pid}))
            return 0
        time.sleep(0.1)
    print(json.dumps({"stopped": None, "note": f"pid {pid} is still answering"}), file=sys.stderr)
    return 1


def takeover(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="pastor takeover",
                                     description="Stop a teammate's task your agent is working on, on your usage.")
    parser.add_argument("action", choices=("stop",))
    parser.add_argument("task", help="the task id, such as t_01JDA0")
    parser.add_argument("--daemon", help="daemon URL")
    args = parser.parse_args(argv)
    url = daemon_url(args.daemon)
    try:
        code, body = request(url, "/takeover/stop", {"task": args.task})
    except (URLError, OSError):
        raise _down(url) from None
    print(json.dumps(body, ensure_ascii=False))
    return 0 if code < 300 else 1


COMMANDS = {"send": send, "status": status, "stop": stop, "takeover": takeover}
