import argparse
import json
import subprocess
import sys
import urllib.request
from typing import List

KEY_HEADER = "X-Pastor-Key"
TIMEOUT_S = 20


def _updates(text: str) -> List[dict]:
    updates = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 4:
            updates.append(dict(zip(("local_ref", "local_sha", "remote_ref", "remote_sha"), parts)))
    return updates


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="pastor pre-push", description="Ask the Pastor daemon whether a push may go.")
    parser.add_argument("--daemon", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("remote", nargs="?", default="origin")
    parser.add_argument("url", nargs="?", default="")
    args = parser.parse_args(argv)
    updates = _updates(sys.stdin.read())
    if not updates:
        return 0
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                              check=True).stdout.strip()
        with open(args.key_file, encoding="utf-8") as file:
            key = file.read().partition(":")[2].strip()
        body = json.dumps({"root": root, "remote": args.remote, "updates": updates}).encode()
        request = urllib.request.Request(f"{args.daemon}/hook/pre-push", data=body, method="POST",
                                         headers={"Content-Type": "application/json", KEY_HEADER: key})
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            answer = json.loads(response.read())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Pastor could not check this push ({exc}); it goes ahead unchecked.", file=sys.stderr)
        return 0
    for line in answer.get("refused") or []:
        print(line, file=sys.stderr)
    return 1 if answer.get("refused") else 0
