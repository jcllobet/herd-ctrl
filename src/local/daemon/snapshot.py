import fnmatch
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from typing import Dict, Iterable, List, NamedTuple, Optional

from contract.records import INLINE_DIFF_BYTES, MAX_FILES, RECORD_BYTES, check_work_record, diff_sha256, record_bytes
from contract.platform import log_event
from local.daemon.model import SECRETS

REF = "refs/pastor/work/"
BRANCH = "pastor/work/"
TOO_LARGE = 5 * 1024 * 1024
NEVER_SHARE = (".env*", "*.pem", "*.key", "id_*", "credentials*")
TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
ASSIGNMENT = re.compile(r"(?i)\b\w*(?:key|token|secret|passw(?:or)?d|pwd|credential)\w*['\"]?\s*[:=]\s*"
                        r"['\"]?([A-Za-z0-9+/_.~=-]{20,})")
ENTROPY_BITS = 4.0
EMPTY_SHA = "0" * 40
PUSH_SECONDS = 60
AUTHOR = {f"GIT_{who}_{part}": value for who in ("AUTHOR", "COMMITTER")
          for part, value in (("NAME", "Pastor"), ("EMAIL", "pastor@localhost"))}


class Saved(NamedTuple):
    base: str
    commit: Optional[str]
    ref: str
    taken_at_ms: int
    files: list
    diff: str
    withheld: list
    on_main: List[str]


def _git(root: str, *args: str, env: Optional[dict] = None, stdin: str = "", check: bool = True,
         timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, text=True, env=env,
                          check=check, timeout=timeout)


def _out(root: str, *args: str, **kwargs) -> str:
    return _git(root, *args, **kwargs).stdout


def _inside(path: str) -> Optional[str]:
    clean = os.path.normpath(path).replace(os.sep, "/")
    if os.path.isabs(path) or clean == "." or clean.startswith("../") or clean == ".." or "\n" in clean:
        return None
    if clean == ".git" or clean.startswith(".git/"):
        return None
    return clean


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def holds_secret(added: str) -> bool:
    if any(pattern.search(added) for pattern, _ in SECRETS):
        return True
    return any(_entropy(m.group(1)) > ENTROPY_BITS for m in ASSIGNMENT.finditer(added))


def _sections(diff: str) -> List[str]:
    return [s for s in re.split(r"(?m)^(?=diff --git )", diff) if s]


def _added(section: str) -> str:
    body = section.split("\n@@", 1)
    if len(body) < 2:
        return ""
    return "\n".join(line[1:] for line in body[1].split("\n") if line.startswith("+"))


def _stage(root: str, env: dict, head: str, paths: List[str], base: Dict[str, str]) -> str:
    _git(root, "read-tree", head, env=env)
    present = [p for p in paths if os.path.isfile(os.path.join(root, p))]
    shas = _out(root, "hash-object", "-w", "--stdin-paths", env=env, stdin="".join(p + "\n" for p in present)).split()
    lines = []
    for path, sha in zip(present, shas):
        mode = "100755" if os.stat(os.path.join(root, path)).st_mode & 0o111 else "100644"
        lines.append(f"{mode} {sha}\t{path}\n")
    lines += [f"0 {EMPTY_SHA}\t{p}\n" for p in paths if p not in present and p in base]
    _git(root, "update-index", "--index-info", env=env, stdin="".join(lines))
    return _out(root, "write-tree", env=env).strip()


def _diff(root: str, old: str, new: str) -> tuple:
    stats = _out(root, "diff", "--numstat", "-z", "--no-renames", old, new).split("\0")
    rows = [s.split("\t", 2) for s in stats if s]
    text = _out(root, "-c", "core.quotePath=true", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
                "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", old, new)
    return rows, _sections(text)


def _on_main(root: str, since: Optional[str]) -> List[str]:
    if not since:
        return []
    mine = _git(root, "rev-list", f"{since}..HEAD", check=False)
    main = _git(root, "rev-list", f"{since}..refs/remotes/origin/main", check=False)
    if mine.returncode or main.returncode:
        return []
    landed = set(main.stdout.split())
    return [c for c in mine.stdout.split() if c in landed]


def save(root: str, task: str, paths: Iterable[str], since: Optional[str] = None, keep: bool = True) -> Saved:
    if not TASK.match(task):
        raise ValueError(f"task {task!r} cannot name a git ref")
    taken_at_ms = int(time.time() * 1000)
    head = _out(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    wanted = sorted({p for p in (_inside(p) for p in paths) if p})
    listed = _out(root, "--literal-pathspecs", "ls-tree", "-r", "-z", head, "--", *wanted) if wanted else ""
    base = {path: meta.split()[2] for meta, path in (line.split("\t", 1) for line in listed.split("\0") if line)}
    ignored = set(_out(root, "check-ignore", "-z", "--stdin", stdin="".join(p + "\0" for p in wanted),
                       check=False).split("\0"))
    withheld, kept = [], []
    for path in wanted:
        full = os.path.join(root, path)
        if any(fnmatch.fnmatchcase(os.path.basename(path), shape) for shape in NEVER_SHARE):
            withheld.append({"path": path, "why": "never_share"})
        elif path in ignored:
            withheld.append({"path": path, "why": "ignored"})
        elif os.path.isfile(full) and os.path.getsize(full) > TOO_LARGE:
            withheld.append({"path": path, "why": "too_large"})
        elif os.path.isfile(full) or path in base:
            kept.append(path)
    scratch = tempfile.mkdtemp(prefix="pastor-index-")
    env = {**os.environ, "GIT_INDEX_FILE": os.path.join(scratch, "index")}
    try:
        tree = _stage(root, env, head, kept, base)
        rows, sections = _diff(root, head, tree)
        secret = {row[2] for row, section in zip(rows, sections) if holds_secret(_added(section))}
        if secret:
            withheld += [{"path": p, "why": "secret"} for p in sorted(secret)]
            kept = [p for p in kept if p not in secret]
            tree = _stage(root, env, head, kept, base)
            pairs = [(r, s) for r, s in zip(rows, sections) if r[2] not in secret]
            rows, sections = [r for r, _ in pairs], [s for _, s in pairs]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    files = [{"path": path, "change": "added" if path not in base else "deleted" if not os.path.isfile(
        os.path.join(root, path)) else "modified", "added": int(a) if a != "-" else 0,
              "removed": int(r) if r != "-" else 0, "region": None, "binary": a == "-"} for a, r, path in rows]
    commit = None
    if rows:
        commit = _out(root, "commit-tree", tree, "-p", head, "-m", f"pastor work on {task}",
                      env={**os.environ, **AUTHOR}).strip()
        if keep:
            _git(root, "update-ref", REF + task, commit)
    withheld.sort(key=lambda w: w["path"])
    if withheld:
        log_event("record.withheld", task=task, files=[(w["path"], w["why"]) for w in withheld])
    return Saved(head, commit, REF + task, taken_at_ms, files, "".join(sections), withheld, _on_main(root, since))


def push(root: str, saved: Saved, remote: str = "origin") -> Optional[str]:
    if not saved.commit:
        return None
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    task = saved.ref[len(REF):]
    for target in (REF + task, "refs/heads/" + BRANCH + task):
        try:
            result = _git(root, "push", "--porcelain", "--quiet", remote, f"+{saved.commit}:{target}", env=env,
                          check=False, timeout=PUSH_SECONDS)
        except subprocess.TimeoutExpired:
            return None
        if result.returncode == 0:
            return target
        if "[remote rejected]" not in result.stdout + result.stderr:
            return None
    return None


def _first_hunks(diff: str, budget: int) -> str:
    kept = []
    for section in _sections(diff):
        hunks = re.split(r"(?m)^(?=@@ )", section)
        kept.append("".join(hunks[:2]))
    text = "".join(kept).encode()
    if len(text) <= budget:
        return text.decode()
    cut = text[:budget]
    return cut[:cut.rfind(b"\n") + 1].decode(errors="ignore")


def work_record(saved: Saved, *, task: str, repo: str, seq: int, kind: str, agent: str, harness: Optional[str],
                note: str, landed: Optional[str], reason: Optional[str] = None, resets_at_ms: Optional[int] = None,
                at_ms: Optional[int] = None) -> dict:
    snap = {"ref": landed, "commit": saved.commit, "taken_at_ms": saved.taken_at_ms} if landed and saved.commit else None
    record = {"task": task, "repo": repo, "seq": seq, "kind": kind, "agent": agent, "harness": harness,
              "at_ms": int(time.time() * 1000) if at_ms is None else at_ms, "reason": reason,
              "resets_at_ms": resets_at_ms, "base": saved.base, "on_main": saved.on_main[:MAX_FILES],
              "snapshot": snap, "files": saved.files[:MAX_FILES], "diff": saved.diff, "diff_truncated": False,
              "diff_sha256": diff_sha256(saved.diff), "withheld": saved.withheld[:MAX_FILES], "note": note}
    budget = INLINE_DIFF_BYTES
    while len(record["diff"].encode()) > INLINE_DIFF_BYTES or record_bytes(record) > RECORD_BYTES:
        record["diff"], record["diff_truncated"] = _first_hunks(saved.diff, budget), True
        budget -= max(record_bytes(record) - RECORD_BYTES, 0) + 64
        if budget < 0:
            break
    return check_work_record(record)


def edited_after(root: str, paths: Iterable[str], taken_at_ms: int) -> List[str]:
    late = []
    for path in paths:
        try:
            if os.stat(os.path.join(root, path)).st_mtime_ns // 1_000_000 > taken_at_ms:
                late.append(path)
        except FileNotFoundError:
            continue
    return late
