import json, os, sys, time
d = json.load(sys.stdin)
log = os.environ["INTENT_LOG"]
ti = d.get("tool_input", {})
path = ti.get("file_path") or ti.get("path") or ""
rec = {"t": round(time.time(), 3), "tool": d.get("tool_name"), "file": os.path.basename(path),
       "old": (ti.get("old_string") or "")[:60]}
with open(log, "a") as f:
    f.write(json.dumps(rec) + "\n")
flag = log + ".denied"
if d.get("tool_name") in ("Edit", "Write", "MultiEdit") and path.endswith("calc.py") and not os.path.exists(flag):
    open(flag, "w").close()
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "Pastor: jan/claude holds function total() in calc.py for task 42 and is changing its signature. Do not edit total(). Make your change outside total(), then retry."}}))
