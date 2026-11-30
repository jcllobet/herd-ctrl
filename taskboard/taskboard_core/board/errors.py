from __future__ import annotations

from typing import Optional


class BoardError(Exception):
    """A refusal in the Board protocol: an HTTP status, a code to branch on, and a message to read."""

    def __init__(self, status: int, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint

    def body(self) -> dict:
        error = {"code": self.code, "message": self.message}
        if self.hint:
            error["hint"] = self.hint
        return {"error": error}


def invalid(message: str) -> BoardError:
    return BoardError(400, "invalid_request", message)


def forbidden(message: str) -> BoardError:
    return BoardError(403, "forbidden", message)


def message_not_found(ref: str) -> BoardError:
    return BoardError(404, "message_not_found", f"no message {ref}")


def not_kept(code: str, what: str) -> BoardError:
    return BoardError(501, code, f"this board keeps no {what}")
