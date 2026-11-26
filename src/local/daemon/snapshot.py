import errno
import fnmatch
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import zlib
from contextlib import contextmanager
from typing import Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from contract.records import (INLINE_DIFF_BYTES, MAX_FILES, RECORD_BYTES, check_work_record, diff_sha256,
                              outside, record_bytes)
from contract.platform import log_event
from local.daemon.model import NEVER_SHARE, holds_secret

REF = "refs/pastor/work/"
BRANCH = "pastor/work/"
TOO_LARGE = 5 * 1024 * 1024
BINARY_BYTES = 1024 * 1024
MAX_PATHS = 1000
MAX_BYTES = 64 * 1024 * 1024
MAX_READS = 5000
MAX_NAME = 1000
MAX_LISTED = 100_000
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x00\x00\x01\x00", b"wOFF", b"wOF2", b"%PDF-")
TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
EMPTY_SHA = "0" * 40
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
GITLINK = "160000"
PUSH_SECONDS = 60
GIT_SECONDS = 60
CHECKOUT_SECONDS = 8
AUTHOR = {f"GIT_{who}_{part}": value for who in ("AUTHOR", "COMMITTER")
          for part, value in (("NAME", "Pastor"), ("EMAIL", "pastor@localhost"))}
INCLUDE, WITHHOLD, SKIP = "include", "withhold", "skip"
UNREAD = "unread"
NEUTRAL = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
           "-c", "core.quotePath=true", "-c", "protocol.ext.allow=never", "-c", "push.recurseSubmodules=no",
           "-c", "push.gpgSign=false", "-c", "commit.gpgSign=false", "-c", "submodule.recurse=false",
           "-c", "fetch.recurseSubmodules=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
           "--attr-source=" + EMPTY_TREE)
NETWORK_ENV = ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT", "GIT_ASKPASS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",
               "GIT_SSL_NO_VERIFY", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "GIT_PROXY_COMMAND", "GIT_EXEC_PATH")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
LINK_ERRNO = (errno.ELOOP, errno.EMLINK)
GONE_ERRNO = (errno.ENOENT, errno.ENOTDIR, *LINK_ERRNO)


class Failed(Exception):
    pass


class Seen(NamedTuple):
    kind: str
    data: Optional[bytes] = None
    mode: Optional[str] = None
    links: int = 1
    size: int = 0


class Verdict(NamedTuple):
    path: str
    verdict: str
    why: Optional[str] = None
    mode: Optional[str] = None
    data: Optional[bytes] = None


class Saved(NamedTuple):
    base: Optional[str]
    commit: Optional[str]
    tree: Optional[str]
    taken_at_ms: int
    files: list
    diff: str
    withheld: list
    on_main: List[str]
    prints: Dict[str, str]
    failed: Optional[str] = None


def _env(network: bool = False, **extra: str) -> dict:
    keep = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or (network and k in NETWORK_ENV)}
    keep.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "GIT_ATTR_NOSYSTEM": "1"})
    if not network:
        keep.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    keep.update(extra)
    return keep


def _verb(args: Tuple[str, ...]) -> str:
    rest = list(args)
    while rest and (rest[0].startswith("-") or rest[0] == ""):
        rest = rest[2:] if rest[0] == "-c" else rest[1:]
    return rest[0] if rest else "git"


def _run(cwd: str, *args: str, env: Optional[dict] = None, stdin: bytes = b"", check: bool = True,
         timeout: float = GIT_SECONDS) -> subprocess.CompletedProcess:
    verb = _verb(args)
    try:
        done = subprocess.run(["git", *NEUTRAL, *args], cwd=cwd, input=stdin, capture_output=True,
                              env=env or _env(), timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Failed(f"git {verb} did not finish in {timeout:.0f} s")
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failed(f"git {verb} could not run ({type(exc).__name__})")
    if check and done.returncode != 0:
        raise Failed(f"git {verb} exited {done.returncode}")
    return done


def _text(done: subprocess.CompletedProcess) -> str:
    return done.stdout.decode("utf-8", "replace").strip()


def _paths(raw: bytes) -> List[str]:
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def toplevel(cwd: str) -> Optional[str]:
    try:
        done = _run(cwd, "rev-parse", "--show-toplevel", check=False, timeout=3)
    except Failed:
        return None
    return os.fsdecode(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None


def shown(path: str) -> Optional[str]:
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if len(path) > MAX_NAME or outside(path):
        return None
    return path


def _stand_in(path: str) -> str:
    return "unnamed-" + hashlib.sha256(os.fsencode(path)).hexdigest()[:16]


def _regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _read(top: int, path: str) -> Seen:
    parts = path.split("/")
    opened: List[int] = []
    try:
        at = top
        for name in parts[:-1]:
            try:
                at = os.open(name, DIR_FLAGS, dir_fd=at)
            except OSError as exc:
                return Seen("absent") if exc.errno in GONE_ERRNO else Seen("error")
            opened.append(at)
        try:
            fd = os.open(parts[-1], FILE_FLAGS, dir_fd=at)
        except OSError as exc:
            if exc.errno in LINK_ERRNO:
                try:
                    return Seen("link", os.fsencode(os.readlink(parts[-1], dir_fd=at)), "120000")
                except OSError:
                    return Seen("error")
            return Seen("absent") if exc.errno in (errno.ENOENT, errno.ENOTDIR) else Seen("error")
        opened.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return Seen("other")
        chunks, left = [], TOO_LARGE + 1
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return Seen("file", b"".join(chunks), "100755" if info.st_mode & 0o111 else "100644", info.st_nlink,
                    info.st_size)
    except OSError:
        return Seen("error")
    finally:
        for fd in opened:
            os.close(fd)


def _content(clean: str, seen: Seen) -> Verdict:
    data = seen.data or b""
    if seen.size > TOO_LARGE or len(data) > TOO_LARGE:
        return Verdict(clean, WITHHOLD, "too_large")
    try:
        text = data.decode("utf-8") if b"\0" not in data else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        if len(data) > BINARY_BYTES or not data.startswith(MAGIC):
            return Verdict(clean, WITHHOLD, "binary")
        text = data.decode("latin-1")
    if holds_secret(text):
        return Verdict(clean, WITHHOLD, "secret")
    return Verdict(clean, INCLUDE, None, seen.mode, data)


def _rule(clean: str, seen: Seen) -> Verdict:
    if seen.kind == "absent":
        return Verdict(clean, INCLUDE)
    if seen.kind in ("other", "error"):
        return Verdict(clean, WITHHOLD, "unreadable")
    if seen.kind == "file" and seen.links > 1:
        return Verdict(clean, WITHHOLD, "hard_link")
    return _content(clean, seen)


def _inside(path: str) -> Optional[str]:
    clean = os.path.normpath(path).replace(os.sep, "/")
    if os.path.isabs(path) or clean in (".", "..") or clean.startswith("../"):
        return None
    if clean == ".git" or clean.startswith(".git/"):
        return None
    return clean


def _ruled(top: int, path: str) -> Tuple[Verdict, Seen]:
    if shown(path) is None:
        return Verdict(_stand_in(path), WITHHOLD, "unreadable"), Seen("unnamed")
    if any(fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], shape) for shape in NEVER_SHARE):
        return Verdict(path, WITHHOLD, "never_share"), Seen("never_share")
    seen = _read(top, path)
    return _rule(path, seen), seen


def decide(root: str, path: str) -> Verdict:
    clean = _inside(path)
    if clean is None:
        return Verdict(path, SKIP, "outside")
    with _opened(root) as top:
        return _ruled(top, clean)[0]


@contextmanager
def _opened(root: str) -> Iterator[int]:
    top = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
    try:
        yield top
    finally:
        os.close(top)


def _print(seen: Seen) -> str:
    if seen.kind in ("file", "link"):
        return f"{seen.kind}:{seen.mode}:{seen.size}:{blob_id(seen.data or b'')}"
    return seen.kind


def _size(print_: str) -> int:
    return int(print_.split(":")[2]) if print_.startswith(("file:", "link:")) else 0


def _blob(print_: str) -> Optional[str]:
    return print_.split(":")[3] if print_.startswith(("file:", "link:")) else None


def _same(entry: Optional[Tuple[str, str]], print_: str) -> bool:
    if entry is None:
        return print_ == "absent"
    return print_.startswith(("file:", "link:")) and print_.split(":")[1] == entry[0] and _blob(print_) == entry[1]


def _key(top: int, path: str) -> Optional[tuple]:
    try:
        info = os.stat(path, dir_fd=top, follow_symlinks=False)
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink


def _holds(path: str, text: str) -> bool:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read() == text
    except OSError:
        return False


def _ignored(path: str, ignored: Set[str]) -> bool:
    parts = path.split("/")
    return path in ignored or any("/".join(parts[:i]) + "/" in ignored for i in range(1, len(parts)))


class Cached(NamedTuple):
    key: tuple
    print: str
    verdict: Verdict
    blob: Optional[str]


class Checkout:
    def __init__(self, root: str):
        self.root = root
        found = _text(_run(root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--git-path",
                           "index", timeout=CHECKOUT_SECONDS)).splitlines()
        if len(found) != 3:
            raise Failed("git rev-parse did not name the checkout's folders")
        self.gitdir, common, self.index = found
        self.objects, self.exclude = os.path.join(common, "objects"), os.path.join(common, "info", "exclude")

    def git(self, *args: str, check: bool = True, network: bool = False) -> subprocess.CompletedProcess:
        return _run(self.root, "--git-dir=" + self.gitdir, *args, env=_env(network), check=check,
                    timeout=CHECKOUT_SECONDS)

    def head(self) -> str:
        return _text(self.git("rev-parse", "--verify", "-q", "HEAD^{commit}"))

    def tracking(self) -> Tuple[Optional[str], Optional[str]]:
        branch = self.git("symbolic-ref", "-q", "HEAD", check=False)
        mine = _text(branch) if branch.returncode == 0 else ""
        refs = self.git("for-each-ref", "--format=%(refname)%00%(symref)%00%(upstream)", "refs/remotes/origin/HEAD",
                        *([mine] if mine else []))
        default, upstream = None, None
        for line in refs.stdout.decode("utf-8", "replace").splitlines():
            name, symref, up = (line.split("\0") + ["", ""])[:3]
            if name == "refs/remotes/origin/HEAD" and symref.startswith("refs/remotes/origin/"):
                default = symref[len("refs/remotes/origin/"):]
            elif name == mine and up.startswith("refs/remotes/origin/"):
                upstream = up[len("refs/remotes/origin/"):]
        return default, upstream

    def url(self, push: bool = False) -> Optional[str]:
        names = ("remote.origin.pushurl", "remote.origin.url") if push else ("remote.origin.url",)
        for name in names:
            url = _text(self.git("config", "--get", name, check=False))
            if url:
                break
        if not url or url.startswith("-"):
            return None
        if "://" in url or re.match(r"^[\w.\-]+@[^:/]+:", url) or os.path.isabs(url):
            return url
        return os.path.normpath(os.path.join(self.root, url))

    def excludes(self) -> List[str]:
        named = _text(self.git("config", "--path", "--get", "core.excludesFile", check=False, network=True))
        return [f for f in (self.exclude, named) if f and _regular(f)]

    def local(self) -> List[str]:
        done = self.git("rev-list", "--objects", "--no-object-names", "--filter=object:type=blob", "--all", "--reflog",
                        "--not", "--remotes=origin", check=False)
        return _text(done).split()[:MAX_LISTED] if done.returncode == 0 else []


class Store:
    def __init__(self, home: str, checkout: Checkout):
        name = hashlib.sha256(os.fsencode(os.path.realpath(checkout.root))).hexdigest()[:16]
        self.dir = os.path.join(home, "snapshots", name + ".git")
        self.checkout = checkout
        self.default: Optional[str] = None
        self.trees: Dict[str, Dict[str, Tuple[str, str]]] = {}
        if not os.path.isdir(os.path.join(self.dir, "objects")):
            os.makedirs(os.path.dirname(self.dir), mode=0o700, exist_ok=True)
            _run(os.path.dirname(self.dir), "init", "-q", "--bare", "--template=", "--", self.dir)
        alternates = os.path.join(self.dir, "objects", "info", "alternates")
        os.makedirs(os.path.dirname(alternates), exist_ok=True)
        if not _holds(alternates, checkout.objects + "\n"):
            with open(alternates, "w", encoding="utf-8") as out:
                out.write(checkout.objects + "\n")

    def git(self, *args: str, network: bool = False, **kwargs) -> subprocess.CompletedProcess:
        return _run(self.dir, "--git-dir=" + self.dir, *args, env=kwargs.pop("env", None) or _env(network), **kwargs)

    def shadow(self, *args: str) -> subprocess.CompletedProcess:
        return _run(self.dir, "-c", "core.bare=false", "--git-dir=" + self.dir, "--work-tree=" + self.checkout.root,
                    *args, env=_env(GIT_INDEX_FILE=self.checkout.index), timeout=CHECKOUT_SECONDS)

    def candidates(self, base: str) -> List[Tuple[str, bool]]:
        raw = self.shadow("diff-index", "-z", "--raw", "--no-renames", "--ignore-submodules=dirty", base, "--").stdout
        fields = raw.split(b"\0")
        found: Dict[str, bool] = {}
        for head, path in zip(fields[0::2], fields[1::2]):
            if head.startswith(b":"):
                found[os.fsdecode(path)] = GITLINK.encode() in head[1:].split(b" ")[:2]
        excludes = [f"--exclude-from={f}" for f in self.checkout.excludes()]
        for path in _paths(self.shadow("ls-files", "-z", "--others", "--exclude-standard", *excludes, "--").stdout):
            found[path.rstrip("/")] = path.endswith("/")
        return sorted(found.items())

    def ignored(self) -> List[str]:
        excludes = [f"--exclude-from={f}" for f in self.checkout.excludes()]
        listed = self.shadow("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", *excludes,
                             "--").stdout
        return _paths(listed)[:MAX_LISTED]

    def blob(self, data: bytes) -> str:
        whole = b"blob %d\0" % len(data) + data
        sha = hashlib.sha1(whole).hexdigest()
        path = os.path.join(self.dir, "objects", sha[:2], sha[2:])
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd, draft = tempfile.mkstemp(dir=os.path.dirname(path))
            with os.fdopen(fd, "wb") as out:
                out.write(zlib.compress(whole))
            os.chmod(draft, 0o444)
            os.replace(draft, path)
        return sha

    def has(self, sha: str) -> bool:
        return self.git("cat-file", "-e", sha + "^{commit}", check=False).returncode == 0

    def entries(self, commit: str) -> Dict[str, Tuple[str, str]]:
        if commit not in self.trees:
            listed = self.git("ls-tree", "-r", "-z", "--full-tree", commit).stdout.split(b"\0")
            found = {}
            for item in listed:
                if item:
                    meta, path = item.split(b"\t", 1)
                    mode, _, sha = meta.decode().split(" ")
                    found[os.fsdecode(path)] = (mode, sha)
            self.trees = {**dict(list(self.trees.items())[-1:]), commit: found}
        return self.trees[commit]

    def base(self, head: str) -> str:
        default, upstream = self.checkout.tracking()
        url = self.checkout.url()
        if not url:
            raise Failed("the checkout has no origin remote")
        self.default = default or self.default or self._ask_default(url)
        if not self.default:
            raise Failed("the origin's default branch is unknown")
        for branch in dict.fromkeys((self.default, upstream)):
            if branch:
                fetched = self.git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", url,
                                   f"+refs/heads/{branch}:refs/remotes/origin/{branch}", network=True, check=False,
                                   timeout=PUSH_SECONDS)
                if fetched.returncode != 0 and branch == self.default:
                    raise Failed("the origin cannot be reached to learn what is on it")
        target = next(b for b in (upstream, self.default) if b and self.has(f"refs/remotes/origin/{b}"))
        done = self.git("merge-base", head, f"refs/remotes/origin/{target}", check=False)
        if done.returncode != 0:
            raise Failed(f"HEAD shares no commit with origin's {target}")
        return _text(done)

    def _ask_default(self, url: str) -> Optional[str]:
        done = self.git("ls-remote", "--symref", url, "HEAD", network=True, check=False, timeout=PUSH_SECONDS)
        found = re.match(r"ref: refs/heads/(\S+)\tHEAD", done.stdout.decode("utf-8", "replace"))
        return found.group(1) if found else None

    def tree(self, base: str, changes: List[Verdict], blobs: Dict[str, str]) -> Tuple[str, Set[str]]:
        scratch = tempfile.mkdtemp(dir=self.dir, prefix="index-")
        env = _env(GIT_INDEX_FILE=os.path.join(scratch, "index"))
        try:
            self.git("read-tree", base, env=env)
            lines = b"".join(f"{v.mode} {blobs[v.path]}\t".encode() + os.fsencode(v.path) + b"\0"
                             if v.mode else f"0 {EMPTY_SHA}\t".encode() + os.fsencode(v.path) + b"\0" for v in changes)
            if lines:
                self.git("update-index", "-z", "--index-info", env=env, stdin=lines)
            kept = set(_paths(self.git("ls-files", "-z", env=env).stdout))
            refused = {v.path for v in changes if v.mode and v.path not in kept}
            return _text(self.git("write-tree", env=env)), refused
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def commit(self, tree: str, base: str, task: str) -> str:
        return _text(self.git("commit-tree", tree, "-p", base, "-m", f"pastor work on {task}", env=_env(**AUTHOR)))

    def diff(self, old: str, new: str) -> Tuple[list, str]:
        kinds = _paths(self.git("diff", "--name-status", "-z", "--no-renames", old, new, "--").stdout)
        change = dict(zip(kinds[1::2], kinds[0::2]))
        stats = self.git("diff", "--numstat", "-z", "--no-renames", old, new, "--").stdout.split(b"\0")
        files = []
        for item in stats:
            if not item:
                continue
            added, removed, path = item.split(b"\t", 2)
            name = os.fsdecode(path)
            files.append({"path": name, "change": {"A": "added", "D": "deleted"}.get(change.get(name, "M"), "modified"),
                          "added": int(added) if added != b"-" else 0, "removed": int(removed) if removed != b"-" else 0,
                          "region": None, "binary": added == b"-"})
        text = self.git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--src-prefix=a/",
                        "--dst-prefix=b/", old, new, "--").stdout.decode("utf-8", "replace")
        return files, text

    def on_main(self, since: Optional[str], head: str) -> List[str]:
        if not since or not self.default:
            return []
        mine = self.git("rev-list", f"{since}..{head}", check=False)
        main = self.git("rev-list", f"{since}..refs/remotes/origin/{self.default}", check=False)
        if mine.returncode or main.returncode:
            return []
        landed = set(_text(main).split())
        return [c for c in _text(mine).split() if c in landed]

    def push(self, task: str, commit: str) -> Optional[str]:
        url = self.checkout.url(push=True)
        if not url:
            return None
        for target in (REF + task, "refs/heads/" + BRANCH + task):
            try:
                result = self.git("push", "--porcelain", "--quiet", "--no-verify", url, f"+{commit}:{target}",
                                  network=True, check=False, timeout=PUSH_SECONDS)
            except Failed:
                return None
            if result.returncode == 0:
                return target
            if b"[remote rejected]" not in result.stdout + result.stderr:
                return None
        return None


class Project:
    def __init__(self, home: str, root: str):
        self.checkout = Checkout(root)
        self.store = Store(home, self.checkout)
        self.cache: Dict[str, Cached] = {}

    def look(self, top: int, path: str, budget: List[int]) -> Tuple[Cached, Optional[bytes]]:
        key = _key(top, path)
        known = self.cache.get(path)
        if key is not None and known is not None and known.key == key:
            return known, None
        if budget[0] <= 0 or budget[1] <= 0:
            return Cached((), UNREAD, Verdict(path, WITHHOLD, "too_many"), None), None
        budget[0] -= 1
        verdict, seen = _ruled(top, path)
        budget[1] -= len(seen.data or b"")
        found = Cached(key or (), _print(seen), verdict._replace(data=None), None)
        if key is not None:
            self.cache[path] = found
        return found, verdict.data

    def stored(self, top: int, path: str, found: Cached, data: Optional[bytes], budget: List[int]) -> Cached:
        if found.blob or found.verdict.mode is None:
            return found
        if data is None:
            self.cache.pop(path, None)
            found, data = self.look(top, path, budget)
            if found.verdict.verdict != INCLUDE or data is None:
                return found
        found = found._replace(blob=self.store.blob(data))
        if found.key:
            self.cache[path] = found
        return found

    def links(self, base: str) -> List[str]:
        return [path for path, (mode, _) in self.store.entries(base).items() if mode == GITLINK]


class Snapshots:
    def __init__(self, home: str):
        self.home = home
        self.projects: Dict[str, Project] = {}

    def project(self, root: str) -> Project:
        if root not in self.projects:
            self.projects[root] = Project(self.home, root)
        return self.projects[root]

    def baseline(self, root: str) -> Tuple[str, dict]:
        project = self.project(root)
        head = project.checkout.head()
        base = project.store.base(head)
        budget = [MAX_READS, MAX_BYTES]
        with _opened(root) as top:
            prints = {path: "nested" if nested else project.look(top, path, budget)[0].print
                      for path, nested in project.store.candidates(base)}
        return head, {"base": base, "prints": prints, "ignored": project.store.ignored(),
                      "blobs": project.checkout.local()}

    def save(self, root: str, task: str, baseline: dict, since: Optional[str] = None,
             shared: Optional[Dict[str, str]] = None) -> Saved:
        if not TASK.match(task):
            raise ValueError(f"task {task!r} cannot name a git ref")
        if not {"base", "prints", "ignored", "blobs"} <= set(baseline):
            raise Failed("the checkout was read at the claim by an older daemon")
        taken_at_ms = int(time.time() * 1000)
        project = self.project(root)
        head = project.checkout.head()
        base = project.store.base(head)
        theirs = baseline["prints"]
        claimed = project.store.entries(baseline["base"]) if base != baseline["base"] else None
        ignored = set(baseline["ignored"])
        person = ({_blob(p) for p in theirs.values()} | set(baseline["blobs"])) - {None, EMPTY_BLOB}
        changes: List[Tuple[Verdict, Optional[str]]] = []
        withheld: Dict[str, str] = {}
        prints: Dict[str, str] = {}
        reads, room = [MAX_READS, MAX_BYTES], [MAX_PATHS, MAX_BYTES]
        with _opened(root) as top:
            for path, nested in project.store.candidates(base):
                name = shown(path) or _stand_in(path)
                if nested:
                    if path not in theirs:
                        withheld[name] = "nested_repo"
                    continue
                if path not in theirs and _ignored(path, ignored):
                    withheld[name] = "ignored"
                    continue
                if path not in theirs and room[0] <= 0:
                    withheld[name] = "too_many"
                    continue
                if theirs.get(path) == UNREAD:
                    continue
                now, data = project.look(top, path, reads)
                if path in theirs and now.print in (theirs[path], UNREAD):
                    continue
                if claimed is not None and path not in theirs and _same(claimed.get(path), now.print):
                    continue
                prints[path] = now.print
                if shared is not None and shared.get(path) == now.print:
                    continue
                if path in theirs or _blob(now.print) in person:
                    withheld[name] = "before_claim"
                    continue
                room[0] -= 1
                size = _size(now.print)
                if now.verdict.verdict != INCLUDE:
                    withheld[name] = now.verdict.why or "unreadable"
                elif size > room[1]:
                    withheld[name] = "too_large"
                else:
                    now = project.stored(top, path, now, data, reads)
                    if now.verdict.verdict != INCLUDE:
                        withheld[name] = now.verdict.why or "unreadable"
                        continue
                    room[1] -= size
                    changes.append((now.verdict, now.blob))
        withheld.update({shown(p) or _stand_in(p): "nested_repo" for p in project.links(base)})
        blobs = {v.path: blob for v, blob in changes if blob}
        tree, refused = project.store.tree(base, [v for v, _ in changes], blobs)
        withheld.update({shown(p) or _stand_in(p): "unreadable" for p in refused})
        files, diff, commit = [], "", None
        if tree != _text(project.store.git("rev-parse", base + "^{tree}")):
            commit = project.store.commit(tree, base, task)
            files, diff = project.store.diff(base, commit)
        listed = [{"path": path, "why": why} for path, why in sorted(withheld.items())]
        if listed:
            log_event("record.left_out", task=task, files=[(w["path"], w["why"]) for w in listed[:MAX_FILES]])
        return Saved(base, commit, tree, taken_at_ms, files, diff, listed, project.store.on_main(since, head), prints)

    def push(self, root: str, task: str, commit: str) -> Optional[str]:
        return self.project(root).store.push(task, commit)

    def last(self, root: str, snap: Optional[dict], why: str) -> Saved:
        taken = int(time.time() * 1000)
        try:
            store = self.project(root).store
            commit = (snap or {}).get("commit")
            if commit and store.has(commit):
                base = _text(store.git("rev-parse", commit + "^"))
                files, diff = store.diff(base, commit)
                return Saved(base, None, None, taken, files, diff, [], [], {}, why)
        except (Failed, OSError) as exc:
            log_event("record.last_snapshot_unread", error=str(exc))
        return Saved(None, None, None, taken, [], "", [], [], {}, why)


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
    shown_snap = {k: snap[k] for k in ("ref", "commit", "taken_at_ms")} if snap else None
    if saved.failed:
        why = f"\nPastor could not take a new snapshot ({saved.failed[:200]}); the files and diff are from the " \
              f"last snapshot that reached the origin."
        note = note[:4000 - len(why)] + why
    record = {"task": task, "repo": repo, "seq": seq, "kind": kind, "agent": agent, "harness": harness,
              "at_ms": int(time.time() * 1000) if at_ms is None else at_ms, "reason": reason,
              "resets_at_ms": resets_at_ms, "base": saved.base, "on_main": saved.on_main[:MAX_FILES],
              "snapshot": shown_snap, "files": saved.files[:MAX_FILES], "diff": saved.diff, "diff_truncated": False,
              "diff_sha256": diff_sha256(saved.diff), "withheld": saved.withheld[:MAX_FILES], "note": note[:4000]}
    budget = INLINE_DIFF_BYTES
    while len(record["diff"].encode()) > INLINE_DIFF_BYTES or record_bytes(record) > RECORD_BYTES:
        record["diff"], record["diff_truncated"] = _first_hunks(saved.diff, max(budget, 0)), True
        budget -= max(record_bytes(record) - RECORD_BYTES, 0) + 64
        if budget < 0:
            break
    while record_bytes(record) > RECORD_BYTES and (record["withheld"] or record["files"]):
        longer = "withheld" if len(record["withheld"]) >= len(record["files"]) else "files"
        record[longer] = record[longer][:-1]
    return check_work_record(record)
