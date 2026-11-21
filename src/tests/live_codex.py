import os
import secrets
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from live_claude import ANSWER_PEERS, LiveRun, delivered, evidence_root, tool_hook, tree, waiter


def inline_codex(root: str) -> bool:
    run = LiveRun(os.path.join(root, "codex"))
    tag = f"L78-CODEX-{secrets.token_hex(2).upper()}"
    busy, linger = f"{tag}-BUSY", f"{tag}-LINGER"
    checks = (f"delivered:{busy}:tool_boundary_hook", f"answered:{busy}",
              f"delivered:{linger}:linger_hook", f"answered:{linger}")
    try:
        inline = run.install_twice("codex", "jesus", "--inline")
        args_file = os.path.join(run.dir, "codex-args.txt")
        with open(args_file, "w") as out:
            out.write(inline.stdout)
        run.drive("drive_codex.py", "--project", run.project["jesus"], "--run", run.dir, "--label", "jesus",
                  "--port", run.port["jesus"], "--args-file", args_file, "--timeout", "300", "--say",
                  "Run the shell command 'sleep 4; echo c1', then the shell command 'sleep 4; echo c2', one at a "
                  "time. " + ANSWER_PEERS + " Then reply DONE.")
        at = run.wait_log("jesus", "first pre-tool from Codex", tool_hook("codex", "/hook/pre-tool"))
        run.send("jan", "jesus", f"{busy} Which file in this repo defines refund()?")
        at = run.wait_log("jesus", "delivered at a tool boundary", delivered("tool_boundary_hook"), at)
        at = run.wait_log("jesus", "linger waiter parked after the turn ended", waiter("linger_hook"), at)
        time.sleep(1)
        run.send("jan", "jesus", f"{linger} Which test file covers refunds?")
        run.wait_log("jesus", "delivered in the linger window", delivered("linger_hook"), at)
        for driver in run.drivers:
            driver.wait(300)
        return run.verdict(*checks)
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        run.note(f"FAIL {exc}")
        run.verdict(*checks)
        return False
    finally:
        run.close()


def yes_files_load(root: str) -> bool:
    run = LiveRun(os.path.join(root, "codex-yes"))
    home, codex_home = os.path.join(run.dir, "home-yes"), os.path.join(run.dir, "codex-home")
    os.makedirs(home)
    server = f"pastor.py mcp --daemon http://127.0.0.1:{run.port['jesus']} --harness codex"
    try:
        installed = run.pastor("install", "codex", "--project", run.project["jesus"], "--daemon-port",
                               run.port["jesus"], "--yes", home=home, codex_home=codex_home)
        written = sorted(tree(codex_home))
        run.note(f"install codex --yes into CODEX_HOME wrote {written}; files under HOME: {sorted(tree(home))}")
        if installed.returncode or written != ["config.toml", "hooks.json"] or tree(home):
            run.note(f"FAIL install: {installed.stdout}{installed.stderr}")
            return False
        log = open(os.path.join(run.dir, "codex-yes.out"), "w")
        codex = subprocess.Popen(["codex", "exec", "--dangerously-bypass-hook-trust", "--skip-git-repo-check", "--json",
                                  "Say hi."], cwd=run.project["jesus"], stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, env={**os.environ, "CODEX_HOME": codex_home})
        run.drivers.append(codex)
        mcp_seen = False
        end = time.time() + 60
        while time.time() < end and codex.poll() is None:
            mcp_seen = mcp_seen or bool(subprocess.run(["pgrep", "-f", server], capture_output=True).stdout.strip())
            time.sleep(0.2)
        events = run.daemon_events("jesus")
        hooked = sorted({e.get("route") for e in events if e.get("event") == "daemon.hook" and e.get("harness") == "codex"})
        registered = [e["agent"] for e in events if e.get("event") == "daemon.registered"]
        ok = "/hook/session" in hooked and any(a.startswith("jesus/codex#") for a in registered) and mcp_seen
        run.note(f"{'PASS' if ok else 'FAIL'} --yes files in Codex: hook routes {hooked}, registered {registered}, "
                 f"pastor MCP server started: {mcp_seen}")
        return ok
    finally:
        run.close()


def main() -> int:
    root = evidence_root()
    results = {"codex --inline": inline_codex(root), "codex --yes files": yes_files_load(root)}
    for name, ok in results.items():
        print(f"{name}: {'PASS' if ok else 'FAIL'}  evidence {root}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
