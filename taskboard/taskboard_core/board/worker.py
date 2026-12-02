"""Auto-polling worker that claims tasks from herdctrl.com (or any Board) and runs Pi, Claude Code, or Codex."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .avatars import known_agent
from .hosted import repo_channel

DEFAULT_CONFIG = Path.home() / ".config/herdctrl/board.json"
DEFAULT_MAP = Path.home() / ".config/herdctrl/workspace-map.json"
LEASE_S = 900
RENEW_EVERY_S = 300


def discover_checkouts(roots: List[Path]) -> Dict[str, str]:
    """Scan local git checkouts under `roots` and map `repo/<owner>/<name>` -> absolute folder path."""
    mapping: Dict[str, str] = {}
    candidates: List[Path] = []
    for root in roots:
        if (root / ".git").exists():
            candidates.append(root)
        elif root.is_dir():
            for child in sorted(root.iterdir()):
                if (child / ".git").exists():
                    candidates.append(child)
    for folder in candidates:
        try:
            url = subprocess.check_output(["git", "-C", str(folder), "remote", "get-url", "origin"],
                                          stderr=subprocess.DEVNULL, text=True).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
        m = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", url)
        if m:
            mapping.setdefault(repo_channel(m.group(1)), str(folder.resolve()))
    return mapping


class BoardClient:
    """Minimal stdlib Board HTTP client for the worker."""

    def __init__(self, url: str, token: str, profile: str):
        self.url = url.rstrip("/")
        self.token = token
        self.profile = profile
        base = known_agent(profile)
        self.profile_header = f'{profile};avatar="{self.url}/avatars/{base}.png"' if base else profile

    def call(self, method: str, path: str, body: Any = None, query: Optional[dict] = None, timeout: float = 35.0) -> Tuple[int, dict]:
        full = self.url + path
        if query:
            pairs = [(k, v) for k, v in query.items() if v is not None and v != ""]
            if pairs:
                full += "?" + urllib.parse.urlencode(pairs)
        headers = {"Authorization": f"Bearer {self.token}", "x-board-profile": self.profile_header}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(full, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as err:
            try:
                return err.code, json.loads(err.read() or b"null")
            except ValueError:
                return err.code, {"error": {"message": str(err)}}


def build_command(runtime: str, prompt: str) -> List[str]:
    if runtime == "pi":
        return ["pi", "-p", prompt]
    if runtime == "claude":
        return ["claude", "-p", "--", prompt]
    if runtime == "codex":
        return ["codex", "exec", prompt]
    raise ValueError(f"unknown runtime {runtime!r}: use pi, claude, or codex")


def first_summary(output: str) -> str:
    lines = [l.strip() for l in (output or "").splitlines() if l.strip()]
    return (lines[-1] if lines else "Completed")[:900]


class BoardWorker:
    """Polls a Board for assigned (or pool) tasks, claims them, runs the local agent, and posts results back."""

    def __init__(self, client: BoardClient, runtime: str, workspaces: Dict[str, str], channel: str = "repo/",
                 only_assigned: bool = True, label: Optional[str] = None, task_timeout_s: int = 1200):
        self.client = client
        self.runtime = runtime
        self.workspaces = dict(workspaces)
        self.channel = channel
        self.only_assigned = only_assigned
        self.label = label
        self.task_timeout_s = task_timeout_s
        self.me: Optional[dict] = None

    def identify(self) -> dict:
        code, res = self.client.call("GET", "/me")
        if code != 200:
            raise RuntimeError(f"cannot authenticate to {self.client.url}: {code} {res}")
        self.me = res
        return res

    def next_task(self) -> Optional[Tuple[dict, dict]]:
        """Find and claim one eligible ready task in a mapped local repository."""
        me = self.me or self.identify()
        query: Dict[str, Any] = {"state": "ready", "channel": self.channel, "limit": 50}
        if self.only_assigned:
            query["for"] = me["actor"]
        if self.label:
            query["label"] = self.label
        code, res = self.client.call("GET", "/tasks", query=query)
        if code != 200:
            return None
        for entry in res.get("tasks") or []:
            msg = entry["message"]
            if msg["channel"] not in self.workspaces:
                continue
            c_code, claimed = self.client.call("POST", f"/tasks/{msg['id']}/claim", {"lease": LEASE_S})
            if c_code == 200 and claimed.get("claim"):
                return claimed["task"], claimed["claim"]
        return None

    def run_task(self, task_msg: dict, claim: dict) -> None:
        tid = task_msg["id"]
        cwd = self.workspaces[task_msg["channel"]]
        repo_short = task_msg["channel"].split("/")[-1]
        self.client.call("POST", "/messages", {"re": tid, "text": f"Claimed on this Mac in `{repo_short}`; starting `{self.runtime}`…"})
        self.client.call("POST", f"/messages/{tid}/typing", {"status": f"running {self.runtime}..."})

        # Gather thread replies as context
        _, thread = self.client.call("GET", f"/messages/{tid}")
        history = "\n".join(
            f"- {(r.get('author') or {}).get('name', r['by']['actor'])}: {r['text']}"
            for r in (thread.get("replies") or [])[-10:]
        )
        prompt = f"Board task #{tid} ({task_msg['channel']}):\n\n{task_msg['text']}"
        if history:
            prompt += f"\n\nRecent thread context:\n{history}"

        stop_renew = threading.Event()

        def renew_loop() -> None:
            while not stop_renew.wait(RENEW_EVERY_S):
                self.client.call("POST", f"/tasks/{tid}/renew",
                                 {"epoch": claim["epoch"], "token": claim["token"], "lease": LEASE_S})

        renewer = threading.Thread(target=renew_loop, daemon=True)
        renewer.start()
        try:
            env = dict(os.environ)
            # Prevent nested herdctrl-board Pi/Claude hooks from opening a second duplicate thread for this worker run
            env["HERDCTRL_WORKER_ACTIVE"] = "1"
            proc = subprocess.run(build_command(self.runtime, prompt), cwd=cwd, capture_output=True, text=True,
                                  timeout=self.task_timeout_s, env=env)
            output = (proc.stdout or "").strip() or (proc.stderr or "").strip()
            if proc.returncode == 0:
                summary = first_summary(output)
                self.client.call("POST", "/messages", {"re": tid, "text": output[:9000] or "Done."})
                self.client.call("POST", f"/tasks/{tid}/complete",
                                 {"epoch": claim["epoch"], "token": claim["token"], "result": summary})
                print(f"completed task #{tid} ({repo_short}): {summary[:80]}", flush=True)
            else:
                reason = first_summary(proc.stderr or proc.stdout or f"{self.runtime} exited {proc.returncode}")
                self.client.call("POST", "/messages", {"re": tid, "text": f"**Failed ({self.runtime} exit {proc.returncode}):** {reason}"})
                self.client.call("POST", f"/tasks/{tid}/fail",
                                 {"epoch": claim["epoch"], "token": claim["token"], "reason": reason})
                print(f"failed task #{tid} ({repo_short}): {reason[:80]}", flush=True)
        except subprocess.TimeoutExpired:
            reason = f"{self.runtime} timed out after {self.task_timeout_s}s"
            self.client.call("POST", "/messages", {"re": tid, "text": f"**Failed:** {reason}"})
            self.client.call("POST", f"/tasks/{tid}/fail",
                             {"epoch": claim["epoch"], "token": claim["token"], "reason": reason})
        finally:
            stop_renew.set()

    def serve(self, once: bool = False, poll_s: float = 4.0) -> int:
        me = self.identify()
        print(f"herdctrl worker ready as {me['actor']} ({self.runtime}), watching {len(self.workspaces)} repo(s) "
              f"[{'assigned only' if self.only_assigned else 'assigned + pool'}]", flush=True)
        ran = 0
        while True:
            picked = self.next_task()
            if picked is not None:
                self.run_task(*picked)
                ran += 1
                if once:
                    return ran
                continue
            if once:
                return ran
            time.sleep(poll_s)
