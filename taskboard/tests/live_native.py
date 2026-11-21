"""Run an opt-in provider smoke test: python3 tests/live_native.py pi codex claude."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "taskboard"


def check(runtime):
    """Verify a real agent reads a unique value from its checkout and reports it to the HTTP board."""
    with tempfile.TemporaryDirectory(prefix=f"herd-{runtime}-") as directory:
        root = Path(directory)
        repo = root / "checkout"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        marker = secrets.token_hex(6)
        (repo / "receipt.txt").write_text(marker + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("TASKBOARD_")}
        env["TASKBOARD_TOKEN"] = secrets.token_urlsafe()
        server = subprocess.Popen([CLI, "--db", root / "board.db", "serve", "--port", "0"], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def call(*args):
            with subprocess.Popen([CLI, *args, "--json"], env=env, stdout=subprocess.PIPE, text=True) as run:
                try:
                    stdout, _ = run.communicate(timeout=240)
                except subprocess.TimeoutExpired:
                    run.terminate()
                    raise
                if run.returncode:
                    raise RuntimeError(f"{runtime}: {args[0]} exited {run.returncode}: {stdout}")
                return json.loads(stdout)

        try:
            env["TASKBOARD_URL"] = server.stdout.readline().strip()
            task = call("add", "Read receipt.txt from this checkout. Report its exact contents as the "
                        "completed result. Leave files unchanged.", "--to", runtime)
            result = call("work", "--agent", runtime, "--runtime", runtime, "--cwd", repo, "--once")
            detail = call("show", str(task["id"]))
            if (detail["state"] != "done" or marker not in (result.get("result") or "")
                    or detail["target"] != runtime or detail["notes"][-1]["author"] != runtime):
                raise AssertionError(f"{runtime} did not report the checkout receipt: {result!r}")
            print(f"{runtime}: passed", flush=True)
        finally:
            server.terminate()
            server.wait(timeout=5)
            server.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtimes", nargs="+", choices=("pi", "codex", "claude"))
    runtimes = parser.parse_args().runtimes
    with ThreadPoolExecutor(len(runtimes)) as pool:
        list(pool.map(check, runtimes))
