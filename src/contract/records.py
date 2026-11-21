import hashlib
import json

from contract.platform import PastorError
from contract.schema import parse

SCHEMA = "work_record@1"
BLOCK_SCHEMA = "pastor.work_record@1"
INLINE_DIFF_BYTES = 32 * 1024
RECORD_BYTES = 64 * 1024
MAX_FILES = 200
HINT = "Build the record as contract/schemas/work_record@1.schema.json and contract/CONTRACT.md describe it."


def diff_sha256(diff: str) -> str:
    return hashlib.sha256(diff.encode()).hexdigest()


def record_bytes(record: dict) -> int:
    return len(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode())


def check_work_record(record) -> dict:
    parse(SCHEMA, record)
    size = record_bytes(record)
    if size > RECORD_BYTES:
        raise PastorError("invalid_input", f"$: the work record is {size} bytes and must stay under {RECORD_BYTES}",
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
    return record
