import fnmatch
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections import Counter
from typing import Dict, List, NamedTuple, Optional

from contract.records import INLINE_DIFF_BYTES, MAX_FILES, RECORD_BYTES, check_work_record, diff_sha256, record_bytes
from contract.platform import log_event
from local.daemon.model import SECRETS

REF = "refs/pastor/work/"
BRANCH = "pastor/work/"
TOO_LARGE = 5 * 1024 * 1024
BINARY_BYTES = 1024 * 1024
NEVER_SHARE = (".env*", "*.pem", "*.key", "id_*", "credentials*")
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x00\x00\x01\x00", b"wOFF", b"wOF2", b"%PDF-")
TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
ASSIGNMENT = re.compile(r"(?i)\b\w*(?:key|token|secret|passw(?:or)?d|pwd|credential)\w*['\"]?\s*[:=]\s*"
                        r"['\"]?([A-Za-z0-9+/_.~=-]{20,})")
ENTROPY_BITS = 4.0
EMPTY_SHA = "0" * 40
PUSH_SECONDS = 60
AUTHOR = {f"GIT_{who}_{part}": value for who in ("AUTHOR", "COMMITTER")
          for part, value in (("NAME", "Pastor"), ("EMAIL", "pastor@localhost"))}
INCLUDE, WITHHOLD, SKIP = "include", "withhold", "skip"


class Verdict(NamedTuple):
    path: str
    verdict: str
    why: Optional[str] = None
    mode: Optional[str] = None
    data: Optional[bytes] = None


class Saved(NamedTuple):
    base: str
    commit: Optional[str]
    tree: str
    taken_at_ms: int
    files: list
    diff: str
    withheld: list
    on_main: List[str]


def _env(**extra: str) -> dict:
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0", **extra}


def _git(root: str, *args: str, env: Optional[dict] = None, stdin: str = "", check: bool = True,
         timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, text=True,
                          env=env or _env(), check=check, timeout=timeout)


def _out(root: str, *args: str, **kwargs) -> str:
    return _git(root, *args, **kwargs).stdout


def _inside(path: str) -> Optional[str]:
    clean = os.path.normpath(path).replace(os.sep, "/")
    if os.path.isabs(path) or clean in (".", "..") or clean.startswith("../") or "\n" in clean:
        return None
    if clean == ".git" or clean.startswith(".git/"):
        return None
    return clean


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def holds_secret(text: str) -> bool:
    if any(pattern.search(text) for pattern, _ in SECRETS):
        return True
    return any(_entropy(m.group(1)) > ENTROPY_BITS for m in ASSIGNMENT.finditer(text))


def _read(full: str, seen: os.stat_result) -> Optional[bytes]:
    try:
        fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        now = os.fstat(fd)
        if not stat.S_ISREG(now.st_mode) or (now.st_dev, now.st_ino) != (seen.st_dev, seen.st_ino):
            return None
        chunks, left = [], TOO_LARGE + 1
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _content(clean: str, data: bytes, mode: str) -> Verdict:
    if len(data) > TOO_LARGE:
        return Verdict(clean, WITHHOLD, "too_large")
    try:
        text = data.decode("utf-8") if b"\0" not in data else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        if len(data) <= BINARY_BYTES and data.startswith(MAGIC):
            return Verdict(clean, INCLUDE, None, mode, data)
        return Verdict(clean, WITHHOLD, "binary")
    if holds_secret(text):
        return Verdict(clean, WITHHOLD, "secret")
    return Verdict(clean, INCLUDE, None, mode, data)


def decide(root: str, path: str) -> Verdict:
    clean = _inside(path)
    if clean is None:
        return Verdict(path, SKIP, "outside")
    parts = clean.split("/")
    for depth in range(1, len(parts)):
        try:
            if stat.S_ISLNK(os.lstat(os.path.join(root, *parts[:depth])).st_mode):
                return Verdict(clean, SKIP, "beyond_link")
        except OSError:
            break
    if any(fnmatch.fnmatchcase(parts[-1], shape) for shape in NEVER_SHARE):
        return Verdict(clean, WITHHOLD, "never_share")
    full = os.path.join(root, *parts)
    try:
        seen = os.lstat(full)
    except FileNotFoundError:
        return Verdict(clean, INCLUDE)
    except OSError:
        return Verdict(clean, SKIP, "unreadable")
    if stat.S_ISLNK(seen.st_mode):
        return _content(clean, os.fsencode(os.readlink(full)), "120000")
    if not stat.S_ISREG(seen.st_mode):
        return Verdict(clean, SKIP, "not_a_file")
    if seen.st_size > TOO_LARGE:
        return Verdict(clean, WITHHOLD, "too_large")
    data = _read(full, seen)
    if data is None:
        return Verdict(clean, SKIP, "unreadable")
    return _content(clean, data, "100755" if seen.st_mode & 0o111 else "100644")


def _print(root: str, path: str) -> Optional[list]:
    try:
        seen = os.lstat(os.path.join(root, path))
    except OSError:
        return None
    return [stat.S_IFMT(seen.st_mode), seen.st_size, seen.st_mtime_ns]


def changed(root: str) -> List[str]:
    tracked = _out(root, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "HEAD").split("\0")
    fresh = _out(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({p.rstrip("/") for p in tracked + fresh if p})


def fingerprints(root: str) -> Dict[str, Optional[list]]:
    return {path: _print(root, path) for path in changed(root)}


def _since(root: str, baseline: Dict[str, Optional[list]], after_ms: Optional[int]) -> List[str]:
    paths = []
    for path in changed(root):
        now = _print(root, path)
        if path in baseline and baseline[path] == now:
            continue
        if after_ms is not None and (now is None or now[2] // 1_000_000 <= after_ms):
            continue
        paths.append(path)
    return paths


def _blobs(root: str, kept: List[Verdict]) -> Dict[str, str]:
    stored = [v for v in kept if v.data is not None]
    if not stored:
        return {}
    scratch = tempfile.mkdtemp(prefix="pastor-blobs-")
    try:
        names = []
        for i, verdict in enumerate(stored):
            name = os.path.join(scratch, str(i))
            with open(name, "wb") as out:
                out.write(verdict.data)
            names.append(name)
        shas = _out(root, "hash-object", "-w", "--no-filters", "--stdin-paths",
                    stdin="".join(n + "\n" for n in names)).split()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return {v.path: sha for v, sha in zip(stored, shas)}


def _tree(root: str, head: str, kept: List[Verdict], blobs: Dict[str, str]) -> str:
    scratch = tempfile.mkdtemp(prefix="pastor-index-")
    env = _env(GIT_INDEX_FILE=os.path.join(scratch, "index"))
    try:
        _git(root, "read-tree", head, env=env)
        lines = [f"{v.mode} {blobs[v.path]}\t{v.path}\n" if v.data is not None else f"0 {EMPTY_SHA}\t{v.path}\n"
                 for v in kept]
        _git(root, "update-index", "--index-info", env=env, stdin="".join(lines))
        return _out(root, "write-tree", env=env).strip()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _diff(root: str, old: str, new: str) -> tuple:
    kinds = _out(root, "diff", "--name-status", "-z", "--no-renames", old, new).split("\0")
    change = {path: kind for kind, path in zip(kinds[0::2], kinds[1::2]) if path}
    stats = [s.split("\t", 2) for s in _out(root, "diff", "--numstat", "-z", "--no-renames", old, new).split("\0") if s]
    files = [{"path": path, "change": {"A": "added", "D": "deleted"}.get(change.get(path, "M"), "modified"),
              "added": int(a) if a != "-" else 0, "removed": int(r) if r != "-" else 0, "region": None,
              "binary": a == "-"} for a, r, path in stats]
    text = _out(root, "-c", "core.quotePath=true", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
                "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", old, new)
    return files, text


def _on_main(root: str, since: Optional[str]) -> List[str]:
    if not since:
        return []
    mine = _git(root, "rev-list", f"{since}..HEAD", check=False)
    main = _git(root, "rev-list", f"{since}..refs/remotes/origin/main", check=False)
    if mine.returncode or main.returncode:
        return []
    landed = set(main.stdout.split())
    return [c for c in mine.stdout.split() if c in landed]


def save(root: str, task: str, baseline: Dict[str, Optional[list]], since: Optional[str] = None,
         after_ms: Optional[int] = None) -> Saved:
    if not TASK.match(task):
        raise ValueError(f"task {task!r} cannot name a git ref")
    taken_at_ms = int(time.time() * 1000)
    head = _out(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    verdicts = [decide(root, path) for path in _since(root, baseline, after_ms)]
    kept = [v for v in verdicts if v.verdict == INCLUDE]
    withheld = [{"path": v.path, "why": v.why} for v in verdicts if v.verdict == WITHHOLD]
    tree = _tree(root, head, kept, _blobs(root, kept))
    files, diff = _diff(root, head, tree)
    commit = None
    if files:
        commit = _out(root, "commit-tree", tree, "-p", head, "-m", f"pastor work on {task}",
                      env=_env(**AUTHOR)).strip()
    left_out = [(v.path, v.why) for v in verdicts if v.verdict != INCLUDE]
    if left_out:
        log_event("record.left_out", task=task, files=left_out)
    return Saved(head, commit, tree, taken_at_ms, files, diff, withheld, _on_main(root, since))


def push(root: str, task: str, commit: str, remote: str = "origin") -> Optional[str]:
    env = _env(GIT_TERMINAL_PROMPT="0")
    for target in (REF + task, "refs/heads/" + BRANCH + task):
        try:
            result = _git(root, "push", "--porcelain", "--quiet", remote, f"+{commit}:{target}",
                          env=env, check=False, timeout=PUSH_SECONDS)
        except subprocess.TimeoutExpired:
            return None
        if result.returncode == 0:
            return target
        if "[remote rejected]" not in result.stdout + result.stderr:
            return None
    return None


def _first_hunks(diff: str, budget: int) -> str:
    kept = []
    for section in re.split(r"(?m)^(?=diff --git )", diff):
        hunks = re.split(r"(?m)^(?=@@ )", section)
        kept.append("".join(hunks[:2]))
    text = "".join(kept).encode()
    if len(text) <= budget:
        return text.decode()
    cut = text[:budget]
    return cut[:cut.rfind(b"\n") + 1].decode(errors="ignore")


def work_record(saved: Saved, *, task: str, repo: str, seq: int, kind: str, agent: str, harness: Optional[str],
                note: str, snap: Optional[dict], reason: Optional[str] = None, resets_at_ms: Optional[int] = None,
                at_ms: Optional[int] = None) -> dict:
    shown = {k: snap[k] for k in ("ref", "commit", "taken_at_ms")} if snap else None
    record = {"task": task, "repo": repo, "seq": seq, "kind": kind, "agent": agent, "harness": harness,
              "at_ms": int(time.time() * 1000) if at_ms is None else at_ms, "reason": reason,
              "resets_at_ms": resets_at_ms, "base": saved.base, "on_main": saved.on_main[:MAX_FILES],
              "snapshot": shown, "files": saved.files[:MAX_FILES], "diff": saved.diff, "diff_truncated": False,
              "diff_sha256": diff_sha256(saved.diff), "withheld": saved.withheld[:MAX_FILES], "note": note}
    budget = INLINE_DIFF_BYTES
    while len(record["diff"].encode()) > INLINE_DIFF_BYTES or record_bytes(record) > RECORD_BYTES:
        record["diff"], record["diff_truncated"] = _first_hunks(saved.diff, budget), True
        budget -= max(record_bytes(record) - RECORD_BYTES, 0) + 64
        if budget < 0:
            break
    return check_work_record(record)
