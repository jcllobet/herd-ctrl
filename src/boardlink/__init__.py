import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MENTION = re.compile(r"@\[([^\]\s]+)\]")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)


class BoardError(Exception):
    def __init__(self, code: str, status: int, message: str, hint: Optional[str] = None):
        super().__init__("%s (%s): %s" % (code, status, message))
        self.code = code
        self.status = status
        self.message = message
        self.hint = hint


def encode_mention(actor_id: str) -> str:
    return "@[%s]" % actor_id


def decode_mentions(text: str) -> List[str]:
    return MENTION.findall(CODE.sub("", text))


def block(schema_id: str, data: Any) -> str:
    return "```json#%s\n%s\n```" % (schema_id, json.dumps(data, separators=(",", ":")))


def _read_token(path: str) -> str:
    content = Path(path).read_text(encoding="utf-8").strip()
    try:
        parsed = json.loads(content)
    except ValueError:
        parsed = content
    return parsed["token"] if isinstance(parsed, dict) else str(parsed)


def _drop_none(body: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in body.items() if value is not None}


class Board:
    page_size = 500

    def __init__(self, url: str, token: str, timeout: float = 10.0, token_file: Optional[str] = None):
        self.url = url.rstrip("/")
        self._token = token
        self._token_file = token_file
        self.timeout = timeout

    @classmethod
    def from_token_file(cls, url: str, path: str) -> "Board":
        return cls(url, _read_token(path), token_file=path)

    def _call(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self._send(*args, **kwargs)
        except BoardError as exc:
            if exc.status != 401 or self._token_file is None:
                raise
            fresh = _read_token(self._token_file)
            if fresh == self._token:
                raise
            self._token = fresh
            return self._send(*args, **kwargs)

    def _send(self, method: str, path: str, body: Any = None, query: Optional[Dict[str, Any]] = None,
              profile: Optional[str] = None, raw: Optional[bytes] = None,
              headers: Optional[Dict[str, str]] = None, timeout: Optional[float] = None,
              binary: bool = False) -> Any:
        url = self.url + path
        if query:
            url += "?" + urllib.parse.urlencode(_drop_none(query), doseq=True)
        sent = {"authorization": "Bearer " + self._token, **(headers or {})}
        if profile:
            sent["x-board-profile"] = profile
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            sent["content-type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=sent)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                content = response.read()
                return content if binary else json.loads(content)
        except urllib.error.HTTPError as exc:
            raise self._refusal(exc) from None
        except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError) as exc:
            raise BoardError("board_unavailable", 0, "could not reach the board at %s: %s" % (self.url, exc),
                             "Check that the Board server is running and BOARD_URL points at it.") from None

    @staticmethod
    def _refusal(exc: urllib.error.HTTPError) -> BoardError:
        content = exc.read()
        try:
            error = json.loads(content)["error"]
            return BoardError(error["code"], exc.code, error.get("message", ""), error.get("hint"))
        except (ValueError, KeyError, TypeError):
            return BoardError("unexpected_response", exc.code, content[:200].decode("utf-8", "replace"))

    def me(self) -> Dict[str, Any]:
        return self._call("GET", "/me")

    def ensure_channel(self, path: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._call("POST", "/channels", {"path": path}, profile=profile)["channel"]

    def post(self, *, channel: Optional[str] = None, re: Optional[str] = None, text: str,
             labels: Optional[Dict[str, str]] = None, id: Optional[str] = None,
             attachments: Optional[List[str]] = None, profile: Optional[str] = None) -> Dict[str, Any]:
        body = _drop_none({"channel": channel, "re": re, "text": text, "labels": labels, "id": id,
                           "attachments": attachments})
        return self._call("POST", "/messages", body, profile=profile)["message"]

    def posted(self, key: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._call("GET", "/posts/" + urllib.parse.quote(key, safe=""), profile=profile)["message"]

    def read_thread(self, root: str) -> Dict[str, Any]:
        page = self._call("GET", "/messages/" + urllib.parse.quote(root, safe=""),
                          query={"after": root, "limit": self.page_size})
        replies = list(page["replies"])
        while len(page["replies"]) == self.page_size:
            page = self._call("GET", "/messages/" + urllib.parse.quote(root, safe=""),
                              query={"after": replies[-1]["id"], "limit": self.page_size})
            replies.extend(page["replies"])
        return {"message": page["message"], "replies": replies}

    def message(self, id: str) -> Dict[str, Any]:
        root = self._call("GET", "/messages/" + urllib.parse.quote(id, safe=""), query={"limit": 1})["message"]
        if root["id"] == id:
            return root
        found = [reply for reply in self.read_thread(root["id"])["replies"] if reply["id"] == id]
        if not found:
            raise BoardError("message_not_found", 404, "no message %s in the thread of %s" % (id, root["id"]))
        return found[0]

    def events(self, after: Optional[str] = None, wait: float = 0, **filters: Any) -> Tuple[List[Dict[str, Any]], str]:
        query = {"after": after, "wait": wait or None, **filters}
        page = self._call("GET", "/events", query=query, timeout=self.timeout + (wait or 0))
        return page["events"], page["cursor"]

    def head(self) -> str:
        return self._call("GET", "/events", query={"last": 1})["cursor"]

    def set_labels(self, id: str, set: Optional[Dict[str, str]] = None, unset: Optional[List[str]] = None,
                   profile: Optional[str] = None) -> None:
        body = _drop_none({"set": set, "unset": unset})
        self._call("POST", "/messages/%s/labels" % urllib.parse.quote(id, safe=""), body, profile=profile)

    def register_schema(self, name: str, version: int, schema: Dict[str, Any],
                        description: Optional[str] = None) -> Dict[str, Any]:
        body = _drop_none({"name": name, "version": version, "schema": schema, "description": description})
        return self._call("POST", "/schemas", body)["schema"]

    def create_task(self, *, channel: str, text: str, labels: Optional[Dict[str, str]] = None,
                    id: Optional[str] = None, profile: Optional[str] = None) -> Dict[str, Any]:
        body = _drop_none({"channel": channel, "text": text, "labels": labels, "id": id})
        return self._call("POST", "/tasks", body, profile=profile)["task"]

    def _task(self, task: str, verb: str, body: Optional[Dict[str, Any]], profile: Optional[str]) -> Dict[str, Any]:
        return self._call("POST", "/tasks/%s/%s" % (urllib.parse.quote(task, safe=""), verb),
                          _drop_none(body or {}), profile=profile)

    def claim(self, task: str, lease_s: int, token: Optional[str] = None,
              profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "claim", {"lease": lease_s, "token": token}, profile)

    def renew(self, task: str, epoch: int, token: str, lease_s: int, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "renew", {"epoch": epoch, "token": token, "lease": lease_s}, profile)

    def release(self, task: str, epoch: int, token: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "release", {"epoch": epoch, "token": token}, profile)["task"]

    def complete(self, task: str, epoch: int, token: str, result: Optional[str] = None,
                 profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "complete", {"epoch": epoch, "token": token, "result": result}, profile)["task"]

    def fail(self, task: str, epoch: int, token: str, reason: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "fail", {"epoch": epoch, "token": token, "reason": reason}, profile)["task"]

    def block(self, task: str, reason: str, kind: Optional[str] = None, epoch: Optional[int] = None,
              token: Optional[str] = None, profile: Optional[str] = None) -> Dict[str, Any]:
        body = {"reason": reason, "kind": kind, "epoch": epoch, "token": token}
        return self._task(task, "block", body, profile)["task"]

    def unblock(self, task: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "unblock", None, profile)["task"]

    def cancel(self, task: str, reason: str, profile: Optional[str] = None) -> Dict[str, Any]:
        return self._task(task, "cancel", {"reason": reason}, profile)["task"]

    def tasks(self, channel: str, state: Optional[str] = None,
              after: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        page = self._call("GET", "/tasks", query={"channel": channel, "state": state, "after": after,
                                                   "limit": self.page_size})
        full = len(page["tasks"]) == self.page_size
        return [task["message"] for task in page["tasks"]], page["cursor"] if full else None

    def upload(self, name: str, content_type: str, data: bytes) -> Dict[str, Any]:
        headers = {"content-type": content_type, "x-board-filename": urllib.parse.quote(name, safe="")}
        return self._call("POST", "/attachments", raw=data, headers=headers)["attachment"]

    def attachment(self, id: str) -> bytes:
        return self._call("GET", "/attachments/" + urllib.parse.quote(id, safe=""), binary=True)
