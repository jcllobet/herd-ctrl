import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from .remote import post_json
from .store import BoardError


def location():
    return Path(os.environ.get("TASKBOARD_SESSION_FILE") or Path.home() / ".config/taskboard/session.json")


def save(session):
    path = location()
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(session, f)
    os.replace(f.name, path)


def read():
    try:
        return json.loads(location().read_text())
    except (ValueError, FileNotFoundError):
        raise BoardError("unauthorized", "run taskboard login or set TASKBOARD_TOKEN") from None


def login(origin, repo, name, kind):
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.path.strip("/") or url.query or url.fragment:
        raise BoardError("invalid_input", "login requires an HTTPS service origin")
    origin = origin.rstrip("/")
    device = post_json(origin + "/auth/device", "", {})
    print(f"Open {device['verification_uri']} and enter {device['user_code']} to sign in.", file=sys.stderr, flush=True)
    interval = device["interval"]
    deadline = time.monotonic() + device["expires_in"]
    while time.monotonic() < deadline:
        time.sleep(interval)
        try:
            issued = post_json(origin + "/auth/login", "", dict(repo=repo, device_code=device["device_code"],
                                                                 name=name, kind=kind))
        except BoardError as exc:
            if exc.code == "slow_down":
                interval += 5
            elif exc.code != "authorization_pending":
                raise
            continue
        if not issued["url"].startswith(origin + "/boards/"):
            raise BoardError("unauthorized", "unexpected issuer board URL")
        save({**issued, "origin": origin, "repo": repo})
        return {k: issued[k] for k in ("url", "login", "worker")}
    raise BoardError("unauthorized", "GitHub device login expired")


def credential(url):
    session = read()
    if url and url.rstrip("/") != session["url"]:
        raise BoardError("unauthorized", "session belongs to another board")
    if session["expires"] < time.time() + 30:
        renewed = post_json(session["origin"] + "/auth/refresh", session["session"], {})
        if renewed["url"] != session["url"]:
            raise BoardError("unauthorized", "repository identity changed")
        session.update(renewed)
        save(session)
    return session["url"], session["access_token"]


def logout():
    session = read()
    post_json(session["origin"] + "/auth/logout", session["session"], {})
    location().unlink(missing_ok=True)
