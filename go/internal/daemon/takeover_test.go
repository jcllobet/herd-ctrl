package daemon

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
)

func asEvent(e hubtest.Logged) M {
	return M{"id": e.ID, "space": e.Space, "type": e.Type, "actor": e.Actor, "thread": e.Thread, "data": e.Data}
}

func runs(folder string) []string {
	raw, _ := os.ReadFile(filepath.Join(folder, "claude.log"))
	var out []string
	for _, run := range strings.Split(string(raw), "RUN ")[1:] {
		out = append(out, "RUN "+run)
	}
	return out
}

func TestAHandoffWakeClaimsOnceAndStartsOneSessionInTheTakeoverCloneWithOnlyTheRecord(t *testing.T) {
	h := newHeld(t)
	janCheckout := filepath.Join(h.folder, "jan-checkout")
	git(t, h.folder, "clone", "-q", h.origin, janCheckout)
	janHome := filepath.Join(h.folder, "jan-home")
	write(t, filepath.Join(janHome, "takeovers.json"), `["`+janCheckout+`"]`)
	for _, name := range []string{"claude-settings.json", "claude-mcp.json"} {
		write(t, filepath.Join(janHome, "takeovers", name), "{}")
	}
	stubClaude(t, h.folder)
	jan := h.laptop("jan", janHome, space, 1)
	for _, put := range []struct {
		path  string
		body  M
		owner string
	}{{"/v1/network/settings", M{"token_sharing": "on"}, "jesus"}, {"/v1/network/me/handoffs", M{"give": "auto"}, "jesus"},
		{"/v1/network/me/handoffs", M{"take": "on", "sessions": "on"}, "jan"}} {
		if status, answer := h.hub.Put(put.path, put.body, h.hub.Owner[put.owner]); status != 200 {
			t.Fatalf("%s %d %v", put.path, status, answer)
		}
	}
	sid := "s-jesus-first"
	h.hookAs(sid, "session_start", "/hook/session", nil)
	_, created := h.l.local("pastor_task", M{"action": "create", "text": "Add the refunds export"}, caller(sid))
	task := str(created["id"])
	h.l.local("pastor_task", M{"action": "claim", "task": task}, caller(sid))
	h.edit(sid, "refunds.py", "def refund(amount):\n    return amount\n", 0)
	if status, answer := h.l.local("pastor_task", M{"action": "pause", "task": task, "text": "refund next"}, caller(sid)); status != 200 {
		t.Fatalf("pause %d %v", status, answer)
	}
	eventually(t, 15*time.Second, func() bool { return h.task(task)["state"] == "paused" })
	eventually(t, 15*time.Second, func() bool {
		return h.hub.Scalar(`SELECT count(*) FROM agents WHERE card LIKE '%"takeover":true%' AND presence != 'offline'`) == int64(1)
	})
	h.hub.Tick()
	wake := waitFor(t, 15*time.Second, func() (M, bool) {
		for _, e := range h.hub.Events("wake.queued") {
			if e.Data["reason"] == "handoff" {
				return asEvent(e), true
			}
		}
		return nil, false
	})
	plan(t, h.folder, "SLEEP=20")
	jan.d.OnEvent(wake)
	jan.d.OnEvent(wake)
	first := waitFor(t, 20*time.Second, func() (string, bool) { r := runs(h.folder); return strings.Join(r, ""), len(r) > 0 })
	time.Sleep(500 * time.Millisecond)
	eventually(t, 8*time.Second, func() bool {
		raw, _ := os.ReadFile(filepath.Join(h.folder, "stdin.first"))
		return len(raw) > 0
	})
	started := 0
	for _, run := range runs(h.folder) {
		if strings.Contains(run, "ARG --session-id") {
			started++
		}
	}
	if started != 1 {
		t.Fatalf("%d takeover sessions started", started)
	}
	var claimed []string
	for _, e := range h.hub.Events("handoff.claimed") {
		claimed = append(claimed, strings.Split(e.Actor, "#")[0])
	}
	if strings.Join(claimed, ",") != "jan/claude-code" {
		t.Fatalf("claimed by %v", claimed)
	}
	clone := filepath.Join(janHome, "takeovers", "github.com-acme-payments-5d2d0c30")
	if cwd := strings.TrimSpace(strings.SplitN(first, "\n", 2)[0][len("RUN "):]); guard.Realpath(cwd) != guard.Realpath(clone) {
		t.Fatalf("ran in %s, want %s", cwd, clone)
	}
	prompt, _ := os.ReadFile(filepath.Join(h.folder, "stdin.first"))
	snapshot := obj(obj(h.records(task)[0])["snapshot"])
	for _, step := range []string{"The task: Add the refunds export", "git pull --ff-only origin main",
		"git fetch origin " + str(snapshot["ref"]), "shasum -a 256", "git apply -3", `pastor_task(action="complete"`} {
		if !strings.Contains(string(prompt), step) {
			t.Errorf("the prompt lacks %q", step)
		}
	}
	session := ""
	for _, line := range strings.Split(first, "\n") {
		if session == "-" {
			session = strings.TrimPrefix(line, "ARG ")
			break
		}
		if line == "ARG --session-id" {
			session = "-"
		}
	}
	outside := jan.hook("/hook/pre-tool", M{"session_id": session, "cwd": clone, "hook_event_name": "PreToolUse", "tool_name": "Write",
		"tool_input": M{"file_path": filepath.Join(janCheckout, "mine.py"), "content": "x = 1\n"}}, "claude-code")
	if !strings.Contains(denial(outside), "works only in its own clone") {
		t.Fatalf("outside the clone: %v", outside)
	}
	status, raw := jan.request("POST", "/takeover/stop", M{"task": task}, nil)
	if status != 200 || !strings.Contains(string(raw), "handed_back") {
		t.Fatalf("hand back %d %s", status, raw)
	}
	if paused := obj(h.task(task)["paused"]); paused["reason"] != "handed_back" {
		t.Fatalf("paused %v", h.task(task)["paused"])
	}
	if n := len(runs(h.folder)); n != 1 {
		t.Fatalf("%d turns ran", n)
	}
	for _, private := range []string{h.repo, filepath.Join(h.folder, "home"), sid, filepath.Join(h.folder, sid+".jsonl")} {
		if strings.Contains(string(prompt), private) || strings.Contains(first, private) {
			t.Errorf("%q reached the takeover session", private)
		}
	}
}

func TestTheTakeoverPromptAppliesOnlyAWellFormedSnapshotOfTheNewestSavedRecord(t *testing.T) {
	t.Parallel()
	good := hubtest.Record("t_1", space, 1, "jesus/claude", "paused", M{"reason": "usage_low",
		"snapshot": M{"ref": "refs/pastor/work/t_1", "commit": "c0ffee12", "taken_at_ms": 1}})
	late := hubtest.Record("t_1", space, 2, "jesus/claude", "late_work", nil)
	forged := M{}
	for k, v := range good {
		forged[k] = v
	}
	forged["base"] = "HEAD;touch /tmp/pwned;:"
	steps := func(records ...any) string {
		raw, _ := json.Marshal(records)
		var decoded []any
		json.Unmarshal(raw, &decoded)
		return strings.Split(takeoverPrompt("t_1", "Add refunds", decoded, "main"), "The work record")[0]
	}
	if s := steps(good, late); !strings.Contains(s, "git fetch origin refs/pastor/work/t_1") {
		t.Fatalf("late: %s", s)
	}
	if s := steps(forged); strings.Contains(s, "touch") || !strings.Contains(s, "nothing to apply") {
		t.Fatalf("forged: %s", s)
	}
}

func TestAClosedSessionTheOwnerAllowedIsResumedWithItsMessage(t *testing.T) {
	h := newHeld(t)
	stubClaude(t, h.folder)
	write(t, filepath.Join(h.l.home, client.ResumeFile), `["`+h.repo+`"]`)
	h.hookAs("s-closed", "session_start", "/hook/session", nil)
	agent := AgentID("jesus", "claude-code", "s-closed")
	h.hookAs("s-closed", "session_end", "/hook/session", nil)
	eventually(t, 8*time.Second, func() bool {
		return h.hub.Scalar(`SELECT count(*) FROM agents WHERE id = ? AND presence = 'offline' AND presence_ms IS NOT NULL`, agent) == int64(1)
	})
	sent := h.send("jan/codex#01a1", toAgent(agent), "wake the closed session", M{"space": space})
	run := waitFor(t, 20*time.Second, func() (string, bool) { r := runs(h.folder); return strings.Join(r, ""), len(r) > 0 })
	if !strings.Contains(run, "ARG --resume\nARG s-closed") {
		t.Fatalf("ran %s", run)
	}
	waitFor(t, 8*time.Second, func() (bool, bool) {
		prompt, _ := os.ReadFile(filepath.Join(h.folder, "stdin.first"))
		return true, strings.Contains(string(prompt), "[Pastor] Message "+str(sent["id"]))
	})
	eventually(t, 8*time.Second, func() bool {
		return h.hub.Scalar(`SELECT state FROM receipts WHERE message = ?`, sent["id"]) == "delivered"
	})
}
