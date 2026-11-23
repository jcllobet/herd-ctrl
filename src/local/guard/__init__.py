import os
import subprocess
from typing import Dict, Iterable, List, NamedTuple, Optional

from local.guard.regions import regions
from local.guard.tools import APPLY, NotApplied, ReadFile

Wanted = Dict[str, List[str]]
GIT_S = 5
UNPUSHED = 50


class Edits(NamedTuple):
    wanted: Wanted
    unmatched: Optional[str]


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _on_disk(top: str, parts: List[str]) -> str:
    here, found = top, []
    for part in parts:
        try:
            names = os.listdir(here)
        except OSError:
            names = []
        if part not in names:
            folded = [name for name in names if name.casefold() == part.casefold()]
            part = folded[0] if len(folded) == 1 else part
        found.append(part)
        here = os.path.join(here, part)
    return "/".join(found)


def project_file(path: str, root: str, cwd: str) -> Optional[str]:
    top = os.path.realpath(root)
    rel = os.path.relpath(os.path.realpath(os.path.join(cwd, path)), top)
    return None if rel == os.curdir or rel.startswith(os.pardir) else _on_disk(top, rel.split(os.sep))


def is_edit(tool_name: str) -> bool:
    return tool_name in APPLY


def edit_regions(tool_name: str, tool_input: dict, *, root: str, cwd: str,
                 read_file: ReadFile = read_text) -> Edits:
    apply = APPLY.get(tool_name)
    if apply is None or not isinstance(tool_input, dict):
        return Edits({}, None)
    try:
        changes = apply(tool_input, lambda path: read_file(os.path.normpath(os.path.join(cwd, path))))
    except NotApplied:
        named = tool_input.get("file_path") or tool_input.get("notebook_path")
        return Edits({}, project_file(named, root, cwd) if isinstance(named, str) and named else None)
    wanted: Wanted = {}
    for change in changes:
        file = project_file(change.path, root, cwd)
        if file is not None:
            found = regions(file, change.before, change.after)
            if found:
                wanted[file] = sorted(set(wanted.get(file, [])) | set(found))
    return Edits(wanted, None)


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
    found = set(regions(file, at(root, ref, file), read_text(os.path.join(root, file))))
    tips = ["--branches"] + (["refs/stash"] if git(root, "rev-parse", "-q", "--verify", "refs/stash") else [])
    for commit in (git(root, "rev-list", f"--max-count={UNPUSHED}", *tips, "--not", ref, "--", file) or "").split():
        found.update(changed_in(root, commit, file))
    return sorted(found)
