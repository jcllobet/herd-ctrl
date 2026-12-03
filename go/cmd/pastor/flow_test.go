package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// Ports of test_flow_install.py and test_cli.py: pastor install run as a person runs it, the hooks and the MCP
// server it wrote run as Claude Code and Codex run them against a daemon on the real hub, and pastor install
// --remove putting back every file.

type M = map[string]any

var (
	built     sync.Once
	binary    string
	buildFail error
)

func pastorBinary(t *testing.T) string {
	t.Helper()
	built.Do(func() {
		dir, err := os.MkdirTemp("", "pastor-bin-")
		if err != nil {
			buildFail = err
			return
		}
		binary = filepath.Join(dir, "pastor")
		if out, err := exec.Command("go", "build", "-o", binary, ".").CombinedOutput(); err != nil {
			buildFail = fmt.Errorf("%v: %s", err, out)
		}
	})
	if buildFail != nil {
		t.Fatal(buildFail)
	}
	return binary
}

type flow struct {
	t                *testing.T
	hub              *laptoptest.Hub
	l                *laptoptest.Laptop
	root, home, proj string
	port             string
}

func newFlow(t *testing.T) *flow {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	f := &flow{t: t, root: root, home: filepath.Join(root, "home"), proj: filepath.Join(root, "jan-proj")}
	os.MkdirAll(f.home, 0o755)
	origin := filepath.Join(root, "origin.git")
	laptoptest.Git(t, root, "init", "-q", "--bare", "-b", "main", origin)
	laptoptest.Git(t, root, "clone", "-q", origin, f.proj)
	os.WriteFile(filepath.Join(f.proj, "README.md"), []byte("# Payments\n"), 0o644)
	laptoptest.Git(t, f.proj, "-c", "user.name=jan", "-c", "user.email=jan@example.com", "commit", "-qam", "start", "--allow-empty")
	f.hub = laptoptest.Start(t)
	f.hub.Token("jesus", "jesus/codex#01a1", "demo")
	f.l = f.hub.Laptop("jan", filepath.Join(root, "pastor-home"), daemon.Options{LingerS: 2, Space: "demo"})
	f.port = f.l.URL[strings.LastIndex(f.l.URL, ":")+1:]
	return f
}

func (f *flow) pastor(args ...string) (string, string) {
	f.t.Helper()
	cmd := exec.Command(pastorBinary(f.t), args...)
	cmd.Dir = f.proj
	cmd.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + f.home, "PASTOR_HOME=" + f.l.Home, "PASTOR_LOG=off"}
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	if err := cmd.Run(); err != nil {
		f.t.Fatalf("pastor %v: %v\n%s%s", args, err, out.String(), errOut.String())
	}
	return out.String(), errOut.String()
}

func snapshot(t *testing.T, folder string) map[string]string {
	found := map[string]string{}
	filepath.WalkDir(folder, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		rel, _ := filepath.Rel(folder, path)
		if d.IsDir() {
			if d.Name() == "objects" || d.Name() == "logs" {
				return filepath.SkipDir
			}
			found[rel+"/"] = "dir"
			return nil
		}
		raw, _ := os.ReadFile(path)
		info, _ := d.Info()
		h := sha256.Sum256(raw)
		found[rel] = fmt.Sprintf("%o %s", info.Mode().Perm(), hex.EncodeToString(h[:]))
		return nil
	})
	return found
}

func (f *flow) hookInput(event string, extra M) M {
	body := M{"session_id": "cc-flow", "cwd": f.proj, "hook_event_name": event, "transcript_path": filepath.Join(f.root, "cc-flow.jsonl")}
	for k, v := range extra {
		body[k] = v
	}
	return body
}

func theHandler(groups any) M {
	return groups.([]any)[0].(M)["hooks"].([]any)[0].(M)
}

type ran struct {
	code        int
	out, stderr string
}

// command runs a command hook as Claude Code does: sh -c with the hook's JSON on stdin and only PATH set.
func (f *flow) command(handler M, body M) ran {
	raw, _ := json.Marshal(body)
	cmd := exec.Command("/bin/sh", "-c", handler["command"].(string))
	cmd.Dir, cmd.Env, cmd.Stdin = f.proj, []string{"PATH=" + os.Getenv("PATH")}, bytes.NewReader(raw)
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	err := cmd.Run()
	code := 0
	if exit, ok := err.(*exec.ExitError); ok {
		code = exit.ExitCode()
	}
	return ran{code, out.String(), errOut.String()}
}

// post runs an http hook as Claude Code does: it posts the hook's JSON to the url, with each header's $VAR taken
// from env when the hook allows that variable.
func post(t *testing.T, handler M, body M, env map[string]string) (int, M) {
	raw, _ := json.Marshal(body)
	r, _ := http.NewRequest("POST", handler["url"].(string), bytes.NewReader(raw))
	r.Header.Set("Content-Type", "application/json")
	allowed := map[string]bool{}
	for _, v := range handler["allowedEnvVars"].([]any) {
		allowed[v.(string)] = true
	}
	for name, value := range handler["headers"].(M) {
		r.Header.Set(name, os.Expand(value.(string), func(v string) string {
			if allowed[v] {
				return env[v]
			}
			return ""
		}))
	}
	resp, err := (&http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}}).Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	answer, _ := io.ReadAll(resp.Body)
	var out M
	json.Unmarshal(answer, &out)
	return resp.StatusCode, out
}

func readJSON(t *testing.T, path string) M {
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var out M
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func (f *flow) settings() (M, map[string]string) {
	hooks := readJSON(f.t, filepath.Join(f.proj, ".claude", "settings.json"))["hooks"].(M)
	env := map[string]string{}
	for k, v := range readJSON(f.t, filepath.Join(f.proj, ".claude", "settings.local.json"))["env"].(M) {
		env[k] = v.(string)
	}
	return hooks, env
}

func (f *flow) peerMessage(agent, text string) M {
	sent := f.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, text, nil)
	laptoptest.Eventually(f.t, 10*time.Second, func() bool {
		sessions, _ := f.l.D.Status()["sessions"].([]M)
		for _, s := range sessions {
			if s["agent"] == agent && s["unread"] != 0 {
				return true
			}
		}
		return false
	})
	return sent
}

func TestWhatClaudeInstallWritesAndTheInstalledHooksAndServerReachingTheDaemon(t *testing.T) {
	f := newFlow(t)
	before, home := snapshot(t, f.proj), snapshot(t, f.home)
	first, _ := f.pastor("install", "claude", "--daemon-port", f.port, "--give", "window")
	if !strings.Contains(first, "Your Pastor daemon answers at "+f.l.URL+".") || !strings.Contains(first, "saved your sharing terms") {
		t.Fatalf("install said %q", first)
	}
	installed := snapshot(t, f.proj)
	for _, want := range []string{".claude/settings.json", ".claude/settings.local.json", ".mcp.json", "CLAUDE.md", ".claude/commands/msg.md"} {
		if _, ok := installed[want]; !ok {
			t.Fatalf("no %s", want)
		}
	}
	if !reflect.DeepEqual(snapshot(t, f.home), home) {
		t.Fatal("install wrote in HOME")
	}
	status, terms := f.hub.Get("/v1/network/me/handoffs", f.hub.Owner["jan"])
	if status != 200 || terms["give"] != "window" {
		t.Fatalf("terms %d %v", status, terms)
	}

	hooks, env := f.settings()
	if r := f.command(theHandler(hooks["SessionStart"]), f.hookInput("SessionStart", nil)); r != (ran{0, "", ""}) {
		t.Fatalf("SessionStart %+v", r)
	}
	agent := f.l.Agent("claude-code", "cc-flow")
	laptoptest.Eventually(t, 10*time.Second, func() bool { return f.hub.Live(agent) })
	bash := M{"tool_name": "Bash", "tool_input": M{"command": "sleep 5"}}
	if status, answer := post(t, theHandler(hooks["PreToolUse"]), f.hookInput("PreToolUse", bash), env); status != 200 || len(answer) != 0 {
		t.Fatalf("PreToolUse %d %v", status, answer)
	}
	f.peerMessage(agent, "FLOW-BUSY-1: which database do the refund tests use?")
	status, answer := post(t, theHandler(hooks["PostToolUse"]), f.hookInput("PostToolUse", bash), env)
	if context, _ := answer["hookSpecificOutput"].(M)["additionalContext"].(string); status != 200 || !strings.Contains(context, "FLOW-BUSY-1") {
		t.Fatalf("PostToolUse %d %v", status, answer)
	}
	if status, _ := post(t, theHandler(hooks["PostToolUse"]), f.hookInput("PostToolUse", bash), map[string]string{}); status != 401 {
		t.Fatalf("a hook without the key got %d", status)
	}

	stop := theHandler(hooks["Stop"])
	if stop["async"] != true || stop["asyncRewake"] != true {
		t.Fatalf("Stop %v", stop)
	}
	done := make(chan ran, 1)
	go func() { done <- f.command(stop, f.hookInput("Stop", nil)) }()
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		for _, s := range f.l.D.Status()["sessions"].([]M) {
			if s["agent"] == agent && s["waiting"] == true {
				return true
			}
		}
		return false
	})
	f.peerMessage(agent, "FLOW-IDLE-2: are you there?")
	select {
	case r := <-done:
		if r.code != 2 || r.out != "" || !strings.Contains(r.stderr, "FLOW-IDLE-2") {
			t.Fatalf("rewake %+v", r)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the rewake hook did not wake")
	}

	server := readJSON(t, filepath.Join(f.proj, ".mcp.json"))["mcpServers"].(M)["pastor"].(M)
	var args []string
	for _, a := range server["args"].([]any) {
		args = append(args, a.(string))
	}
	requests := `{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}` + "\n" +
		`{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pastor_status", "arguments": {}}}` + "\n"
	cmd := exec.Command(server["command"].(string), args...)
	cmd.Dir, cmd.Env, cmd.Stdin = f.proj, []string{"PATH=" + os.Getenv("PATH")}, strings.NewReader(requests)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	replies := map[float64]M{}
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		var r M
		json.Unmarshal([]byte(line), &r)
		replies[r["id"].(float64)] = r
	}
	if replies[1]["result"].(M)["serverInfo"].(M)["name"] != "pastor" {
		t.Fatalf("initialize %v", replies[1])
	}
	var shown M
	json.Unmarshal([]byte(replies[2]["result"].(M)["content"].([]any)[0].(M)["text"].(string)), &shown)
	if shown["agent"] != agent {
		t.Fatalf("pastor_status %v", shown)
	}

	removed, _ := f.pastor("install", "claude", "--remove")
	if after := snapshot(t, f.proj); !reflect.DeepEqual(after, before) {
		t.Fatalf("remove left the project changed:\n%v\n%v\n%s", before, after, removed)
	}
}

func TestCodexInlinePrintsOverridesAndWritesNoGlobalFile(t *testing.T) {
	f := newFlow(t)
	before := snapshot(t, f.home)
	out, _ := f.pastor("install", "codex", "--project", f.proj, "--daemon-port", f.port, "--inline")
	if !reflect.DeepEqual(snapshot(t, f.home), before) {
		t.Fatal("wrote in HOME")
	}
	if _, err := os.Stat(filepath.Join(f.proj, "AGENTS.md")); err != nil {
		t.Fatal("no AGENTS.md")
	}
	want := fmt.Sprintf(`command="%s hook linger --daemon http://127.0.0.1:%s --harness codex --key-file %s/daemon.key",timeout=35`,
		pastorBinary(t), f.port, f.l.Home)
	if !strings.Contains(out, want) {
		t.Fatalf("inline arguments lack %s:\n%s", want, out)
	}
}

// TestTheToolHooksAreFasterOverHTTP measures the pre-tool hook end to end both ways Claude Code can call it: a
// command hook starts a pastor process per call; an http hook is one POST to the daemon, on a fresh connection.
// Both are measured in the same run, so what it asserts is the one thing a busy machine cannot change: the POST
// beats starting a process. The p50 and p95 of each are logged.
func TestTheToolHooksAreFasterOverHTTP(t *testing.T) {
	if testing.Short() {
		t.Skip("timing")
	}
	f := newFlow(t)
	f.pastor("install", "claude", "--daemon-port", f.port, "--give", "window")
	hooks, env := f.settings()
	f.command(theHandler(hooks["SessionStart"]), f.hookInput("SessionStart", nil))
	body := f.hookInput("PreToolUse", M{"tool_name": "Bash", "tool_input": M{"command": "ls"}})
	measure := func(call func()) []time.Duration {
		var took []time.Duration
		for range 80 {
			began := time.Now()
			call()
			took = append(took, time.Since(began))
		}
		return took[10:]
	}
	httpHook := theHandler(hooks["PreToolUse"])
	overHTTP := measure(func() {
		if status, _ := post(t, httpHook, body, env); status != 200 {
			t.Fatalf("http hook %d", status)
		}
	})
	f.pastor("install", "claude", "--daemon-port", f.port, "--give", "window", "--hooks", "command")
	hooks, _ = f.settings()
	commandHook := theHandler(hooks["PreToolUse"])
	asCommand := measure(func() {
		if r := f.command(commandHook, body); r.code != 0 {
			t.Fatalf("command hook %+v", r)
		}
	})
	httpP95, commandP95 := percentile(overHTTP, 0.95), percentile(asCommand, 0.95)
	t.Logf("pre-tool hook p50/p95: http %v/%v, command %v/%v", percentile(overHTTP, 0.5), httpP95,
		percentile(asCommand, 0.5), commandP95)
	if httpP95 >= commandP95 {
		t.Fatalf("the http hook took %v at p95, the command hook %v", httpP95, commandP95)
	}
}

func percentile(samples []time.Duration, p float64) time.Duration {
	sorted := slices.Clone(samples)
	sort.Slice(sorted, func(i, j int) bool { return sorted[i] < sorted[j] })
	at := int(p*float64(len(sorted))+0.5) - 1
	return sorted[max(0, min(at, len(sorted)-1))]
}
