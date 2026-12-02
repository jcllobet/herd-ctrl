package hubtest

import (
	"fmt"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// Diff is the change the reference's task_support records carry.
const Diff = "diff --git a/src/payments.py b/src/payments.py\n--- a/src/payments.py\n+++ b/src/payments.py\n" +
	"@@ -1,2 +1,3 @@\n def refund(amount):\n+    assert amount > 0\n     return amount\n"

// Record is a valid work record, as the reference's task_support.record builds one; extra replaces fields.
func Record(task, repo string, seq int, agent, kind string, extra M) M {
	r := M{"task": task, "repo": repo, "seq": seq, "kind": kind, "agent": agent, "harness": "claude-code",
		"at_ms": platform.NowMS(), "reason": nil, "base": "9f2c1e0a", "on_main": []any{},
		"files": []any{M{"path": "src/payments.py", "change": "modified", "added": 1, "removed": 0, "region": "refund()", "binary": false}},
		"diff":  Diff, "diff_truncated": false, "diff_sha256": platform.SHA256(Diff), "withheld": []any{},
		"note": fmt.Sprintf("record %d: refund rejects bad amounts", seq)}
	if kind == "paused" {
		r["reason"] = "usage_limit"
	}
	for k, v := range extra {
		r[k] = v
	}
	return r
}
