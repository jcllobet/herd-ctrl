package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex/codextest"
	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// Ports of test_codex_adapter.py: the hooks and MCP server pastor install codex --yes writes, run as Codex runs
// them; and the steer and wake the reference left for later (test_codex_steer.py), through pastor codex and the
// daemon, against the fake codex.

func TestMain(m *testing.M) {
	if len(os.Args) > 1 && os.Args[1] == "fake-codex" {
		os.Exit(codextest.Main(os.Args[2:]))
	}
	os.Exit(m.Run())
}

type codexFlow struct {
	*flow
	codex string
	hooks M
}

func newCodexFlow(t *testing.T) *codexFlow {
	f := newFlow(t)
	f.pastor("install", "codex", "--project", f.proj, "--daemon-port", f.port, "--yes")
	c := &codexFlow{flow: f, codex: filepath.Join(f.home, ".codex")}
	c.hooks = readJSON(t, filepath.Join(c.codex, "hooks.json"))["hooks"].(M)
	return c
}

func (c *codexFlow) hook(event string, extra M) M {
	c.t.Helper()
	body := M{"session_id": "019a-codex-adapter", "turn_id": "019a-turn-1", "cwd": c.proj,
		"transcript_path": filepath.Join(c.root, "rollout.jsonl"), "hook_event_name": event, "model": "gpt-5.6-luna",
		"permission_mode": "bypassPermissions"}
	for k, v := range extra {
		body[k] = v
	}
	r := c.command(theHandler(c.hooks[event]), body)
	if r.code != 0 {
		c.t.Fatalf("%s hook: %+v", event, r)
	}
	if strings.TrimSpace(r.out) == "" {
		return nil
	}
	var out M
	if err := json.Unmarshal([]byte(r.out), &out); err != nil {
		c.t.Fatalf("%s hook printed %q", event, r.out)
	}
	return out
}

func (c *codexFlow) agent() string {
	agent := c.l.Agent("codex", "019a-codex-adapter")
	laptoptest.Eventually(c.t, 10*time.Second, func() bool { return c.hub.Live(agent) })
	return agent
}

func (c *codexFlow) receipt(message M) (string, string) {
	var state, via string
	laptoptest.Eventually(c.t, 10*time.Second, func() bool {
		for _, r := range c.hub.Receipts("delivered") {
			if r["message"] == message["id"] {
				state, via = r["state"].(string), r["via"].(string)
				return true
			}
		}
		return false
	})
	return state, via
}

func TestABusyCodexGetsTheMessageAsPostToolContext(t *testing.T) {
	c := newCodexFlow(t)
	if c.hook("SessionStart", M{"source": "startup"}) != nil || c.hook("UserPromptSubmit", M{"prompt": "Run the tests"}) != nil {
		t.Fatal("a session hook printed")
	}
	bash := M{"tool_name": "Bash", "tool_input": M{"command": "sleep 3"}, "tool_use_id": "exec-1"}
	if answer := c.hook("PreToolUse", bash); len(answer) != 0 {
		t.Fatalf("PreToolUse %v", answer)
	}
	sent := c.peerMessage(c.agent(), "CX-ADAPTER-1: which database do the refund tests use?")
	post := M{"tool_response": "done"}
	for k, v := range bash {
		post[k] = v
	}
	answer := c.hook("PostToolUse", post)
	out, _ := answer["hookSpecificOutput"].(M)
	context, _ := out["additionalContext"].(string)
	if out["hookEventName"] != "PostToolUse" || !strings.Contains(context, "CX-ADAPTER-1") ||
		!strings.Contains(context, "[Pastor] Message "+sent["id"].(string)) {
		t.Fatalf("PostToolUse %v", answer)
	}
	if _, via := c.receipt(sent); via != "tool_boundary_hook" {
		t.Fatalf("delivered via %s", via)
	}
}

func TestACodexEndingItsTurnLingersAndKeepsGoingWithAMessage(t *testing.T) {
	c := newCodexFlow(t)
	c.hook("SessionStart", M{"source": "startup"})
	agent := c.agent()
	done := make(chan M, 1)
	go func() { done <- c.hook("Stop", M{"stop_hook_active": false}) }()
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		for _, s := range c.l.D.Status()["sessions"].([]M) {
			if s["agent"] == agent && s["waiting"] == true {
				return true
			}
		}
		return false
	})
	sent := c.peerMessage(agent, "CX-ADAPTER-2: are you there?")
	select {
	case answer := <-done:
		if answer["decision"] != "block" || !strings.Contains(answer["reason"].(string), "CX-ADAPTER-2") {
			t.Fatalf("Stop %v", answer)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the linger did not end")
	}
	if _, via := c.receipt(sent); via != "linger_hook" {
		t.Fatalf("delivered via %s", via)
	}
	if answer := c.hook("Stop", M{"stop_hook_active": true}); len(answer) != 0 {
		t.Fatalf("a second Stop %v", answer)
	}
}

func TestTheMCPServerCodexStartsActsAsTheSessionItsHooksRegistered(t *testing.T) {
	c := newCodexFlow(t)
	c.hook("SessionStart", M{"source": "startup"})
	agent := c.agent()
	server := map[string]any{}
	raw, _ := os.ReadFile(filepath.Join(c.codex, "config.toml"))
	in := false
	for _, line := range strings.Split(string(raw), "\n") {
		switch {
		case line == "[mcp_servers.pastor]":
			in = true
		case strings.HasPrefix(line, "["):
			in = false
		case in && strings.Contains(line, " = "):
			k, v, _ := strings.Cut(line, " = ")
			var value any
			json.Unmarshal([]byte(v), &value)
			server[k] = value
		}
	}
	if server["default_tools_approval_mode"] != "approve" {
		t.Fatalf("server %v", server)
	}
	var args []string
	for _, a := range server["args"].([]any) {
		args = append(args, a.(string))
	}
	requests := `{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}` + "\n" +
		`{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pastor_status", "arguments": {}}}` + "\n"
	cmd := exec.Command(server["command"].(string), args...)
	cmd.Dir, cmd.Env, cmd.Stdin = c.proj, []string{"PATH=" + os.Getenv("PATH")}, strings.NewReader(requests)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	sc := bufio.NewScanner(bytes.NewReader(out))
	var status M
	for sc.Scan() {
		var r M
		json.Unmarshal(sc.Bytes(), &r)
		if r["id"] == 2.0 {
			json.Unmarshal([]byte(r["result"].(M)["content"].([]any)[0].(M)["text"].(string)), &status)
		}
	}
	if status["agent"] != agent {
		t.Fatalf("pastor_status %v", status)
	}
}

// liveCodex opens a thread through pastor codex, on the app-server the daemon shares, and registers it as a
// session whose hooks run in this process.
func liveCodex(t *testing.T) (*flow, string, string, string) {
	f := newFlow(t)
	box := filepath.Join(f.root, "codex-box")
	os.MkdirAll(box, 0o755)
	os.MkdirAll(filepath.Join(f.root, "bin"), 0o755)
	stub := codextest.Stub(t, filepath.Join(f.root, "bin"), box)
	t.Setenv("PASTOR_CODEX_BIN", stub)
	t.Cleanup(func() { os.Remove(codex.Socket(f.l.Home)) })
	cmd := exec.Command(pastorBinary(t), "codex", "--model", "gpt-5.6")
	cmd.Dir = f.proj
	cmd.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + f.home, "PASTOR_HOME=" + f.l.Home, "PASTOR_CODEX_BIN=" + stub}
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("pastor codex: %v", err)
	}
	thread := strings.TrimSpace(string(out))
	f.l.Hook("/hook/session", M{"session_id": thread, "turn_id": "t0", "cwd": f.proj, "hook_event_name": "SessionStart"},
		"codex", "ppid", strconv.Itoa(os.Getpid()))
	agent := f.l.Agent("codex", thread)
	laptoptest.Eventually(t, 10*time.Second, func() bool { return f.hub.Live(agent) })
	return f, box, thread, agent
}

func deliveredVia(t *testing.T, f *flow, message M) string {
	var via string
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		for _, r := range f.hub.Receipts("delivered") {
			if r["message"] == message["id"] {
				via = r["via"].(string)
				return true
			}
		}
		return false
	})
	return via
}

func TestAnIdleCodexUnderPastorCodexIsWokenWithATurn(t *testing.T) {
	f, box, thread, agent := liveCodex(t)
	sent := f.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, "CX-WAKE-1: which db?", nil)
	if via := deliveredVia(t, f, sent); via != "resume" {
		t.Fatalf("delivered via %s", via)
	}
	started := codextest.Called(box, "turn/start")
	if len(started) != 1 || started[0]["threadId"] != thread ||
		!strings.Contains(started[0]["input"].([]any)[0].(M)["text"].(string), "[Pastor] Message "+sent["id"].(string)) {
		t.Fatalf("turn/start %v", started)
	}
}

func TestABusyCodexUnderPastorCodexIsSteeredMidTurn(t *testing.T) {
	f, box, thread, agent := liveCodex(t)
	os.WriteFile(filepath.Join(box, "hold"), nil, 0o644)
	c, err := codex.Dial(codex.Socket(f.l.Home))
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	running, err := c.Call("turn/start", M{"threadId": thread, "input": []any{M{"type": "text", "text": "Run the tests"}}})
	if err != nil {
		t.Fatal(err)
	}
	f.l.Hook("/hook/pre-tool", M{"session_id": thread, "turn_id": "t1", "cwd": f.proj, "hook_event_name": "PreToolUse",
		"tool_name": "Bash", "tool_input": M{"command": "make test"}}, "codex", "ppid", strconv.Itoa(os.Getpid()))
	sent := f.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, "CX-STEER-1: the db moved", nil)
	if via := deliveredVia(t, f, sent); via != "steer" {
		t.Fatalf("delivered via %s", via)
	}
	steered := codextest.Called(box, "turn/steer")
	if len(steered) != 1 || steered[0]["expectedTurnId"] != running["turn"].(M)["id"] ||
		!strings.Contains(steered[0]["input"].([]any)[0].(M)["text"].(string), "CX-STEER-1") {
		t.Fatalf("turn/steer %v", steered)
	}
	if after := f.l.Hook("/hook/post-tool", M{"session_id": thread, "turn_id": "t1", "cwd": f.proj, "hook_event_name": "PostToolUse",
		"tool_name": "Bash", "tool_input": M{"command": "make test"}}, "codex").(M); len(after) != 0 {
		t.Fatalf("the steered message came again at the tool boundary: %v", after)
	}
}
