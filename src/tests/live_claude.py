"""Live check: a real Claude Code session, installed with pastor install claude, gets peer messages from a
real hub and daemon at a tool boundary and when idle, and answers them. Runs Claude.app's bundled Claude
Code with the app's own flags (--mode desktop) and the claude CLI (--mode cli), each against its own
disposable hub and daemons from the verifier's launch.sh, on Haiku.

    cd src && python3 -I tests/live_claude.py [--mode desktop|cli|both]

Evidence goes to ~/Documents/agent-mesh/research/verify-runs/l78-<timestamp>/claude-<mode>/, or under
PASTOR_LIVE_RUN when set. Exits 0 only when every verdict passes."""
import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(SRC, "pastor.py")
MESH = os.path.expanduser("~/Documents/agent-mesh")
V = os.environ.get("V") or os.path.join(MESH, ".claude", "skills", "verify-pastor", "bin")


def evidence_root() -> str:
    root = os.environ.get("PASTOR_LIVE_RUN") or os.path.join(
        MESH, "research", "verify-runs", "l78-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(root, exist_ok=True)
    return root


def tree(folder: str) -> dict:
    found = {}
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            path = os.path.join(here, name)
            with open(path, "rb") as file:
                found[os.path.relpath(path, folder)] = hashlib.sha256(file.read()).hexdigest()
    return found


class LiveRun:
    def __init__(self, folder: str):
        self.dir = folder
        os.makedirs(folder, exist_ok=True)
        self.log = open(os.path.join(folder, "live.log"), "a")
        self.drivers = []
        launched = subprocess.run(["sh", os.path.join(V, "launch.sh"), folder], capture_output=True, text=True,
                                  env={**os.environ, "PASTOR_REPO": os.path.dirname(SRC)}, timeout=60)
        exports = launched.stdout.strip().splitlines()[-1] if launched.stdout.strip() else ""
        if launched.returncode != 0 or not exports.startswith("export "):
            raise SystemExit(f"launch.sh failed: {launched.stdout}{launched.stderr}")
        env = dict(pair.split("=", 1) for pair in exports[len("export "):].split())
        self.hub = env["PASTOR_HUB_URL"]
        self.port = {"jesus": env["PASTOR_DAEMON_JESUS"], "jan": env["PASTOR_DAEMON_JAN"]}
        subprocess.run(["sh", os.path.join(SRC, "demo", "setup_demo.sh"), folder], check=True, capture_output=True)
        self.project = {"jesus": os.path.join(folder, "jesus-proj"), "jan": os.path.join(folder, "jan-proj")}
        self.note(f"hub {self.hub} daemons jesus:{self.port['jesus']} jan:{self.port['jan']}")

    def note(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        print(f"{stamp} {line}", flush=True)
        self.log.write(f"{stamp} {line}\n")
        self.log.flush()

    def pastor(self, *argv, home=None, cwd=None, owner=None, codex_home=None) -> subprocess.CompletedProcess:
        env = {**os.environ}
        if home:
            env["HOME"] = home
            env.pop("CODEX_HOME", None)
        if codex_home:
            env["CODEX_HOME"] = codex_home
        if owner:
            env["PASTOR_HOME"] = os.path.join(self.dir, owner)
        return subprocess.run([sys.executable, MAIN, *argv], capture_output=True, text=True, env=env, cwd=cwd,
                              timeout=60)

    def install_twice(self, target: str, owner: str, *extra) -> subprocess.CompletedProcess:
        home = os.path.join(self.dir, f"home-{target}")
        os.makedirs(home, exist_ok=True)
        argv = ["install", target, "--project", self.project[owner], "--daemon-port", self.port[owner], *extra]
        before = sorted(tree(home))
        first = self.pastor(*argv, home=home)
        installed = tree(self.project[owner])
        second = self.pastor(*argv, home=home)
        same = tree(self.project[owner]) == installed
        with open(os.path.join(self.dir, f"install-{target}.txt"), "w") as out:
            out.write(f"$ pastor {' '.join(argv)}  (HOME={home})\n{first.stdout}{first.stderr}\n")
            out.write(f"$ again\n{second.stdout}{second.stderr}\n")
            out.write(f"second run changed no byte: {same}\n"
                      f"files under HOME before: {before}, after: {sorted(tree(home))}\n")
        if first.returncode or second.returncode or not same or tree(home):
            raise SystemExit(f"install {target} failed; see {self.dir}/install-{target}.txt")
        self.note(f"installed {target} into {self.project[owner]} twice; second run changed no byte; HOME untouched")
        return second

    def daemon_events(self, owner: str) -> list:
        events = []
        with open(os.path.join(self.dir, f"daemon-{owner}.log")) as file:
            for line in file:
                if line.startswith("{"):
                    events.append(json.loads(line))
        return events

    def wait_log(self, owner: str, what: str, match, after: int = 0, timeout: float = 180) -> int:
        end = time.time() + timeout
        while time.time() < end:
            events = self.daemon_events(owner)
            for i in range(after, len(events)):
                if match(events[i]):
                    self.note(f"{owner} daemon: {what}")
                    return i + 1
            if self.drivers and all(d.poll() is not None for d in self.drivers):
                break
            time.sleep(0.2)
        raise TimeoutError(f"{owner} daemon log never showed {what}")

    def send(self, sender: str, to: str, text: str) -> None:
        done = self.pastor("send", "--to", to, "--act", "ask", "--text", text,
                           "--daemon", f"http://127.0.0.1:{self.port[sender]}", cwd=self.project[sender], owner=sender)
        self.note(f"{sender} sent to {to}: {text!r} -> {done.stdout.strip()[:160]}")
        if done.returncode:
            raise SystemExit(f"pastor send failed: {done.stderr}")

    def drive(self, script: str, *argv) -> subprocess.Popen:
        out = open(os.path.join(self.dir, f"{os.path.basename(script)}.out"), "w")
        driver = subprocess.Popen([sys.executable, "-I", os.path.join(V, script), *argv], stdout=out,
                                  stderr=subprocess.STDOUT)
        self.drivers.append(driver)
        return driver

    def verdict(self, *checks) -> bool:
        with open(os.path.join(self.dir, "tokens.json")) as file:
            token = json.load(file)["jesus"]["owner"]
        argv = [sys.executable, "-I", os.path.join(V, "verdict.py"), "--run", self.dir, "--hub", self.hub,
                "--token", token]
        for check in checks:
            argv += ["--check", check]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        with open(os.path.join(self.dir, "verdict.txt"), "w") as out:
            out.write(done.stdout + done.stderr)
        for line in done.stdout.splitlines():
            self.note(line)
        return done.returncode == 0

    def close(self) -> None:
        for driver in self.drivers:
            if driver.poll() is None:
                driver.terminate()
                try:
                    driver.wait(10)
                except subprocess.TimeoutExpired:
                    driver.kill()
        for owner in ("jan", "jesus"):
            subprocess.run(["sh", os.path.join(V, "cleanup.sh"), self.dir, self.port[owner]], capture_output=True)
        for owner in ("jan", "jesus"):
            for route in ("hook/wait", "hook/linger"):
                left = subprocess.run(["pgrep", "-f", f"127.0.0.1:{self.port[owner]}/{route}"], capture_output=True,
                                      text=True).stdout.split()
                for pid in left:
                    subprocess.run(["kill", pid], capture_output=True)
                    self.note(f"stopped leftover hook process {pid} ({route})")
        self.log.close()


ANSWER_PEERS = ("Peer agents may message you during this session, now or after you finish. For every peer message, "
                "answer its question with the pastor_send tool and in_reply_to, then quote its token (the word that "
                "starts with L78-) to me in your reply text.")


def tool_hook(harness: str, route: str):
    return lambda e: e.get("event") == "daemon.hook" and e.get("route") == route and e.get("harness") == harness


def delivered(via: str):
    return lambda e: e.get("event") == "receipt.updated" and e.get("state") == "delivered" and e.get("via") == via


def waiter(via: str):
    return lambda e: e.get("event") == "daemon.waiter" and e.get("via") == via


def claude_mode(root: str, mode: str) -> bool:
    run = LiveRun(os.path.join(root, f"claude-{mode}"))
    tag = f"L78-{mode.upper()}-{secrets.token_hex(2).upper()}"
    busy, idle = f"{tag}-BUSY", f"{tag}-IDLE"
    try:
        run.install_twice("claude", "jan")
        run.drive("drive_claude.py", "--mode", mode, "--project", run.project["jan"], "--run", run.dir, "--label", "jan",
                  "--idle-for", "75", "--say",
                  "Run these three shell commands one at a time, each only after the previous one finished: "
                  "'sleep 4; echo s1', then 'sleep 4; echo s2', then 'sleep 4; echo s3'. " + ANSWER_PEERS +
                  " Finish with a one-line summary.")
        at = run.wait_log("jan", "first pre-tool from Claude Code", tool_hook("claude-code", "/hook/pre-tool"))
        run.send("jesus", "jan", f"{busy} Which file in this repo defines refund()?")
        at = run.wait_log("jan", "delivered at a tool boundary", delivered("tool_boundary_hook"), at)
        at = run.wait_log("jan", "rewake waiter parked after the turn ended", waiter("rewake_waiter"), at)
        time.sleep(1)
        run.send("jesus", "jan", f"{idle} Which test file covers refunds?")
        run.wait_log("jan", "delivered to the idle session by the rewake waiter", delivered("rewake_waiter"), at)
        for driver in run.drivers:
            driver.wait(240)
        return run.verdict(f"delivered:{busy}:tool_boundary_hook", f"answered:{busy}",
                           f"delivered:{idle}:rewake_waiter", f"answered:{idle}")
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        run.note(f"FAIL {exc}")
        run.verdict(f"delivered:{busy}:tool_boundary_hook", f"answered:{busy}",
                    f"delivered:{idle}:rewake_waiter", f"answered:{idle}")
        return False
    finally:
        run.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("desktop", "cli", "both"), default="both")
    mode = parser.parse_args().mode
    root = evidence_root()
    results = {m: claude_mode(root, m) for m in (("desktop", "cli") if mode == "both" else (mode,))}
    for m, ok in results.items():
        print(f"claude {m}: {'PASS' if ok else 'FAIL'}  evidence {root}/claude-{m}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
