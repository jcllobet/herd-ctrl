from __future__ import annotations

import base64
import json
import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote, unquote

from .errors import BoardError, invalid

BYTES_MAX = 4 * 1024 * 1024
IMPORT_BYTES_MAX = 25 * 1024 * 1024
PER_MESSAGE_MAX = 10
ID = re.compile(r"^[A-Za-z0-9_-]{22}$")
MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
INLINE = re.compile(r"^(image/(png|jpeg|gif|webp|avif)|video/(mp4|webm)|text/plain)$")
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
         ".avif": "image/avif", ".svg": "image/svg+xml", ".mp4": "video/mp4", ".webm": "video/webm",
         ".mov": "video/quicktime", ".pdf": "application/pdf", ".txt": "text/plain", ".log": "text/plain",
         ".md": "text/markdown", ".json": "application/json", ".csv": "text/csv", ".html": "text/html",
         ".zip": "application/zip"}


def not_found(file_id: str) -> BoardError:
    return BoardError(404, "attachment_not_found", f"no attachment: {file_id}")


def file_name(raw: Optional[str]) -> str:
    """A name as stored: its last path part, without control characters, at most 255 characters."""
    base = re.split(r"[\\/]", raw or "")[-1]
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    return base[:255] or "file"


def name_problem(name: str) -> Optional[str]:
    if name.startswith("."):
        return f"attachment names can't start with a dot: {json.dumps(name)}"
    if any(unicodedata.category(c) == "Cf" or c in "  " for c in name):
        return f"attachment names can't hold invisible formatting characters: {json.dumps(name)}"
    return None


def imported_file_name(raw: Optional[str]) -> str:
    """A platform file name made safe for storage: invisible chars and leading dots stripped."""
    name = file_name(raw)
    name = "".join(c for c in name if unicodedata.category(c) != "Cf" and c not in "\u2028\u2029").lstrip(". \t")
    return file_name(name)


def media_type(raw: Optional[str], name: str) -> str:
    value = (raw or "").split(";")[0].strip().lower()
    if MEDIA_TYPE.match(value) and len(value) <= 255 and value != "application/octet-stream":
        return value
    dot = name.rfind(".")
    return TYPES.get(name[dot:].lower(), "application/octet-stream") if dot > 0 else "application/octet-stream"


class Attachments:
    """Files a board keeps: bytes in a folder beside its log, and who uploaded each in its tables."""

    def __init__(self, log, folder: Path):
        self.log = log
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        log.db.execute("CREATE TABLE IF NOT EXISTS attachments (id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, "
                       "size INTEGER NOT NULL, uploaded_by TEXT)")

    def store(self, name: str, content_type: Optional[str], data: bytes, uploaded_by: str, limit: int = BYTES_MAX) -> dict:
        if len(data) > limit:
            raise BoardError(413, "attachment_too_large", f"a file is at most {limit // (1024 * 1024)} MB")
        file_id = base64.urlsafe_b64encode(secrets.token_bytes(16)).rstrip(b"=").decode()
        kind = media_type(content_type, name)
        path = self.folder / file_id
        path.write_bytes(data)
        os.chmod(path, 0o600)
        with self.log.lock:
            self.log.db.execute("INSERT INTO attachments VALUES (?,?,?,?,?)", (file_id, name, kind, len(data), uploaded_by))
        return {"id": file_id, "name": name, "type": kind, "size": len(data)}

    def upload(self, caller, headers: dict, data: bytes) -> dict:
        try:
            raw_name = unquote(headers.get("x-board-filename", ""), errors="strict")
        except UnicodeDecodeError:
            raise invalid("x-board-filename is a URI-encoded name") from None
        name = file_name(raw_name)
        problem = name_problem(name)
        if problem:
            raise BoardError(400, "invalid_attachment", problem)
        return {"attachment": self.store(name, headers.get("content-type"), data, caller.actor, BYTES_MAX)}

    def import_bytes(self, raw_name: Optional[str], content_type: Optional[str], data: bytes, uploaded_by: str) -> dict:
        """Store a file fetched from a synced platform, up to 25 MB, sanitizing its name."""
        return self.store(imported_file_name(raw_name), content_type, data, uploaded_by, IMPORT_BYTES_MAX)

    def read_bytes(self, file_id: str) -> Optional[bytes]:
        path = self.folder / file_id
        return path.read_bytes() if ID.match(file_id) and path.is_file() else None

    def record(self, file_id: str) -> Optional[dict]:
        if not ID.match(file_id):
            return None
        row = self.log.db.execute("SELECT * FROM attachments WHERE id=?", (file_id,)).fetchone()
        return dict(row) if row else None

    def readable(self, caller, record: dict) -> bool:
        if caller.access.everywhere("read") or record["uploaded_by"] == caller.actor:
            return True
        rows = self.log.db.execute(
            "SELECT channel FROM messages WHERE EXISTS (SELECT 1 FROM json_each(json_extract(doc, '$.attachments')) "
            "WHERE json_extract(value, '$.id') = ?)", (record["id"],))
        return any(caller.access.readable(row[0]) for row in rows)

    def for_write(self, caller, ids: Optional[list]) -> List[dict]:
        """The files a post carries, each one the caller may have; any other answers 404 as if it weren't there."""
        if not ids:
            return []
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise invalid("attachments is a list of attachment IDs")
        if len(ids) > PER_MESSAGE_MAX:
            raise invalid(f"attachments: a message carries at most {PER_MESSAGE_MAX}")
        out = []
        for file_id in dict.fromkeys(ids):
            if not ID.match(file_id):
                raise invalid("invalid attachment id")
            record = self.record(file_id)
            if record is None or not self.readable(caller, record):
                raise not_found(file_id)
            out.append({"id": record["id"], "name": record["name"], "type": record["type"], "size": record["size"]})
        return out

    def download(self, caller, file_id: str) -> tuple:
        record = self.record(file_id)
        if record is None or not self.readable(caller, record):
            raise not_found(file_id)
        data = (self.folder / file_id).read_bytes()
        disposition = "inline" if INLINE.match(record["type"]) else "attachment"
        headers = [("Content-Type", record["type"]), ("Content-Security-Policy", "sandbox"),
                   ("X-Content-Type-Options", "nosniff"),
                   ("Content-Disposition", f"{disposition}; filename*=UTF-8''{quote(record['name'], safe='')}"),
                   ("Cache-Control", "private, max-age=31536000, immutable")]
        return headers, data
