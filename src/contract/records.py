import hashlib
import json
import re

from contract.platform import PastorError, log_event
from contract.schema import parse

SCHEMA = "work_record@1"
BLOCK_SCHEMA = "pastor.work_record_summary@1"
INLINE_DIFF_BYTES = 32 * 1024
RECORD_BYTES = 64 * 1024
MAX_FILES = 200
SUMMARY_FILES = 20
SUMMARY_NOTE = 500
HINT = "Build the record as contract/schemas/work_record@1.schema.json and contract/CONTRACT.md describe it."
DRIVE = re.compile(r"^[A-Za-z]:")


def diff_sha256(diff: str) -> str:
    return hashlib.sha256(diff.encode()).hexdigest()


def record_bytes(record: dict) -> int:
    return len(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode())


def _outside(path: str) -> bool:
    return path.startswith(("/", "\\", "~")) or bool(DRIVE.match(path)) or ".." in re.split(r"[/\\]", path)


def _check_paths(record: dict) -> None:
    named = [(f"$.files[{i}].path", f["path"]) for i, f in enumerate(record["files"])]
    named += [(f"$.withheld[{i}].path", w["path"]) for i, w in enumerate(record["withheld"])]
    named += [(f"$.intents[{i}].file", n["file"]) for i, n in enumerate(record.get("intents") or [])]
    for where, path in named:
        if _outside(path):
            raise PastorError("invalid_input", f"{where}: {path!r} is outside the repository",
                              "Name each file relative to the repository root, with no '..' and no leading '/'.")


def check_work_record(record) -> dict:
    parse(SCHEMA, record)
    size = record_bytes(record)
    if size > RECORD_BYTES:
        raise PastorError("invalid_input", f"$: the work record is {size} bytes, more than {RECORD_BYTES}",
                          "Cut the inline diff to the first hunks of each file and set diff_truncated; "
                          "the snapshot keeps the full diff.")
    diff = len(record["diff"].encode())
    if diff > INLINE_DIFF_BYTES:
        raise PastorError("invalid_input", f"$.diff: {diff} bytes, more than the {INLINE_DIFF_BYTES} inline",
                          "Keep the first hunks of each file, set diff_truncated, and leave the rest to the snapshot.")
    if not record["diff_truncated"] and diff_sha256(record["diff"]) != record["diff_sha256"]:
        raise PastorError("invalid_input", "$.diff_sha256: does not match the diff",
                          "diff_sha256 is the SHA-256 of the full unified diff, in hex.")
    if record["kind"] == "paused" and not record.get("reason"):
        raise PastorError("invalid_input", "$.reason: a paused record says why it paused", HINT)
    _check_paths(record)
    log_event("record.built", task=record["task"], seq=record["seq"], kind=record["kind"])
    return record


def summary(record: dict, attachment: str) -> dict:
    return {"task": record["task"], "repo": record["repo"], "seq": record["seq"], "kind": record["kind"],
            "agent": record["agent"], "at_ms": record["at_ms"], "reason": record.get("reason"),
            "base": record["base"], "snapshot": record.get("snapshot"), "files_total": len(record["files"]),
            "added": sum(f["added"] for f in record["files"]), "removed": sum(f["removed"] for f in record["files"]),
            "files": [{k: f[k] for k in ("path", "change", "added", "removed")} for f in record["files"][:SUMMARY_FILES]],
            "withheld_total": len(record["withheld"]), "note": record["note"][:SUMMARY_NOTE],
            "note_cut": len(record["note"]) > SUMMARY_NOTE, "diff_bytes": len(record["diff"].encode()),
            "diff_sha256": record["diff_sha256"], "diff_truncated": record["diff_truncated"], "attachment": attachment}
