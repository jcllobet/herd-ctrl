import os
import subprocess
from typing import Dict, Iterable, List, Optional

from local.guard.regions import regions
from local.guard.tools import APPLY, NotApplied, ReadFile

Wanted = Dict[str, List[str]]
GIT_S = 5


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def project_file(path: str, root: str, cwd: str) -> Optional[str]:
    full = os.path.normpath(os.path.join(cwd, path))
    rel = os.path.relpath(full, os.path.normpath(root))
    return None if rel == os.curdir or rel.startswith(os.pardir) else rel.replace(os.sep, "/")


def is_edit(tool_name: str) -> bool:
    return tool_name in APPLY


def edit_regions(tool_name: str, tool_input: dict, *, root: str, cwd: str,
                 read_file: ReadFile = read_text) -> Wanted:
    apply = APPLY.get(tool_name)
    if apply is None or not isinstance(tool_input, dict):
        return {}
    try:
        changes = apply(tool_input, lambda path: read_file(os.path.normpath(os.path.join(cwd, path))))
    except NotApplied:
        return {}
    wanted: Wanted = {}
    for change in changes:
        file = project_file(change.path, root, cwd)
        if file is not None:
            found = regions(file, change.before, change.after)
            if found:
                wanted[file] = sorted(set(wanted.get(file, [])) | set(found))
    return wanted


def git(root: str, *args: str) -> Optional[str]:
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def main_ref(root: str) -> Optional[str]:
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main"):
        if git(root, "rev-parse", "--verify", "-q", ref) is not None:
            return ref
    return None


def behind(root: str, files: Iterable[str], landed: Dict[str, List[str]]) -> Optional[str]:
    files = sorted(set(files))
    commits = sorted({commit for file in files for commit in landed.get(file, [])})
    if commits:
        out = git(root, "rev-list", "--max-count=1", *commits, "^HEAD")
        if out is None or out.strip():
            return (out or "").strip() or commits[0]
    ref = main_ref(root)
    newer = git(root, "rev-list", "--max-count=1", f"HEAD..{ref}", "--", *files) if ref else None
    return newer.strip() if newer and newer.strip() else None


def at(root: str, commit: str, file: str) -> Optional[str]:
    return git(root, "show", f"{commit}:{file}")


def changed_in(root: str, commit: str, file: str) -> List[str]:
    return regions(file, at(root, f"{commit}^", file), at(root, commit, file))


def pending(root: str, ref: str, file: str) -> List[str]:
    return regions(file, at(root, ref, file), read_text(os.path.join(root, file)))
