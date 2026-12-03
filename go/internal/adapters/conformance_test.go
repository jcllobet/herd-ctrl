package adapters_test

import (
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex/codextest"
	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// The adapter conformance suite, ported from test_adapter_conformance.py and run for each adapter: every verb
// against the real hub and a laptop daemon, with each harness driven the way it drives the daemon and its CLI
// stubbed (claude by this test binary, codex by codextest), so no model runs. Board's verbs are gone.

type M = map[string]any

// whyStub says why the daemon cannot do a verb with a harness yet; a verb not named here must work.
var whyStub = map[string]map[string]string{
	"codex": {"fork_ask": "Codex has no read-only fork the daemon can drive yet"},
}

func TestMain(m *testing.M) {
	switch {
	case len(os.Args) > 1 && os.Args[1] == "fake-codex":
		os.Exit(codextest.Main(os.Args[2:]))
	case len(os.Args) > 2 && os.Args[1] == "fake-claude":
		os.Exit(fakeClaude(os.Args[2], os.Args[3:]))
	}
	os.Exit(m.Run())
}

// fakeClaude records each run and answers as claude -p does; a run that is not a fork leaves a child behind, as
// a real session's tools may.
func fakeClaude(log string, args []string) int {
	stdin, _ := io.ReadAll(os.Stdin)
	cwd, _ := os.Getwd()
	raw, _ := json.Marshal(M{"argv": args, "cwd": cwd, "stdin": string(stdin)})
	f, _ := os.OpenFile(log, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	f.Write(append(raw, '\n'))
	f.Close()
	fmt.Println(`{"type": "result", "result": "ok"}`)
	return 0
}

type suite struct {
	t       *testing.T
	harness string
	hub     *laptoptest.Hub
	l       *laptoptest.Laptop
	folder  string
	project string
	sid     string
	agent   string
	box     string
	log     string
	fx      struct {
		Payloads    map[string]M   `json:"payloads"`
		Transcripts map[string][]M `json:"transcripts"`
	}
}

func newSuite(t *testing.T, harness string) *suite {
	folder, _ := filepath.EvalSymlinks(t.TempDir())
	s := &suite{t: t, harness: harness, folder: folder, project: filepath.Join(folder, "project"),
		box: filepath.Join(folder, "box"), log: filepath.Join(folder, "claude.log")}
	raw, err := os.ReadFile("../daemon/testdata/claude_code.json")
	if err != nil {
		t.Fatal(err)
	}
	json.Unmarshal(raw, &s.fx)
	laptoptest.Git(t, folder, "init", "-q", "--bare", "-b", "main", filepath.Join(folder, "origin.git"))
	laptoptest.Git(t, folder, "clone", "-q", filepath.Join(folder, "origin.git"), s.project)
	os.WriteFile(filepath.Join(s.project, "calc.py"), []byte("def total(rows):\n    return sum(rows)\n"), 0o644)
	laptoptest.Git(t, s.project, "add", "calc.py")
	laptoptest.Git(t, s.project, "-c", "user.name=jan", "-c", "user.email=jan@example.com", "commit", "-q", "-m", "start")
	laptoptest.Git(t, s.project, "push", "-q", "origin", "main")
	os.MkdirAll(s.box, 0o755)
	self, _ := os.Executable()
	claude := filepath.Join(folder, "claude")
	os.WriteFile(claude, []byte(fmt.Sprintf("#!/bin/sh\nexec %q fake-claude %q \"$@\"\n", self, s.log)), 0o755)
	t.Setenv("PASTOR_CLAUDE_BIN", claude)
	t.Setenv("PASTOR_CODEX_BIN", codextest.Stub(t, folder, s.box))
	t.Setenv("PASTOR_FORK_TIMEOUT_S", "5")
	s.hub = laptoptest.Start(t)
	s.hub.Token("jesus", "jesus/codex#01a1", "demo")
	s.l = s.hub.Laptop("jan", filepath.Join(folder, "home"), daemon.Options{LingerS: 30, Space: "demo"})
	t.Cleanup(func() { os.Remove(codex.Socket(s.l.Home)) })
	s.sid = s.fx.Payloads["session_start"]["session_id"].(string)
	if harness == "codex" {
		s.sid = "019a-codex-conformance"
	}
	s.agent = s.l.Agent(harness, s.sid)
	return s
}

func (s *suite) built(verb string) {
	if why := whyStub[s.harness][verb]; why != "" {
		s.t.Skipf("%s %s is a stub: %s", s.harness, verb, why)
	}
}

// payload is a recorded Claude Code payload, or the same hook as Codex sends it, in the project.
func (s *suite) payload(name string, changes M) M {
	body := M{}
	for k, v := range s.fx.Payloads[name] {
		if k != "recorded" {
			body[k] = v
		}
	}
	transcript := filepath.Join(s.folder, name+".jsonl")
	var lines []string
	for _, line := range s.fx.Transcripts[name] {
		raw, _ := json.Marshal(line)
		lines = append(lines, string(raw))
	}
	os.WriteFile(transcript, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
	body["cwd"], body["transcript_path"], body["session_id"] = s.project, transcript, s.sid
	if s.harness == "codex" {
		body["turn_id"] = "019a-turn-1"
		body["model"] = "gpt-5.6-luna"
		delete(body, "source")
	}
	for k, v := range changes {
		body[k] = v
	}
	return body
}

func (s *suite) hook(route string, body M, ppid int) any {
	return s.l.Hook(route, body, s.harness, "ppid", strconv.Itoa(ppid))
}

func (s *suite) send(name string, changes M) {
	s.hook("/hook/session", s.payload(name, changes), os.Getpid())
}

func (s *suite) start() {
	s.send("session_start", nil)
	laptoptest.Eventually(s.t, 10*time.Second, func() bool { return s.hub.Live(s.agent) })
}

func (s *suite) message(text string) M {
	return s.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": s.agent}}, text, M{"urgency": "normal"})
}

func (s *suite) delivered(message M, via string) {
	s.t.Helper()
	laptoptest.Eventually(s.t, 15*time.Second, func() bool {
		for _, r := range s.hub.Receipts("delivered") {
			if r["message"] == message["id"] && r["via"] == via {
				return true
			}
		}
		return false
	})
}

func (s *suite) usagePath() string {
	return "/v1/agents/" + strings.NewReplacer("/", "%2F", "#", "%23").Replace(s.agent) + "/usage"
}

func each(t *testing.T, test func(*testing.T, *suite)) {
	for _, harness := range []string{"claude-code", "codex"} {
		t.Run(harness, func(t *testing.T) { test(t, newSuite(t, harness)) })
	}
}

func TestIdentify(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("identify")
		s.start()
		card := M{}
		json.Unmarshal([]byte(s.hub.Scalar("SELECT card FROM agents WHERE id = ?", s.agent).(string)), &card)
		if card["owner"] != "jan" || card["harness"] != s.harness || card["kind"] != "local_harness" {
			t.Fatalf("card %v", card)
		}
	})
}

func TestPresenceFromRecordedPayloads(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("presence")
		type row struct {
			name      string
			changes   M
			signal    string
			usage     []any
			rawResets string
		}
		limited := []any{"limited", nil, "stop_failure"}
		rows := []row{{name: "session_start", signal: "session_start"}, {name: "user_prompt_submit", signal: "prompt"}}
		if s.harness == "claude-code" {
			pipe := filepath.Join(s.folder, "pipe.jsonl")
			mkfifo(t, pipe)
			rows = append(rows, row{name: "stop_failure_usage_limit", usage: []any{"limited", 1795356818000.0, "stop_failure"}},
				row{name: "stop_failure_rate_limit", usage: limited},
				row{name: "stop_failure_rate_limit", changes: M{"transcript_path": pipe}, usage: limited},
				row{name: "stop_failure_billing_error", usage: limited})
			for _, bad := range []string{"1e308", "Infinity", "NaN", "-1", "true", "1000000000000000000000000000000", "1" + strings.Repeat("0", 400)} {
				rows = append(rows, row{name: "stop_failure_usage_limit", usage: limited, rawResets: bad})
			}
		}
		rows = append(rows, row{name: "session_end", signal: "session_end"})
		for i, r := range rows {
			changes := r.changes
			if r.rawResets != "" {
				changes = M{"transcript_path": s.resetsAt(i, r.rawResets)}
			}
			before := len(s.hub.Called(s.usagePath()))
			s.send(r.name, changes)
			if r.signal != "" {
				laptoptest.Eventually(t, 10*time.Second, func() bool { return contains(s.hub.Signals(s.agent), r.signal) })
				continue
			}
			body := laptoptest.WaitFor(t, 10*time.Second, func() (M, bool) {
				calls := s.hub.Called(s.usagePath())
				if len(calls) > before {
					return calls[before].Body, true
				}
				return nil, false
			})
			if got := []any{body["state"], body["resets_at_ms"], body["source"]}; fmt.Sprint(got) != fmt.Sprint(r.usage) {
				t.Fatalf("%s %s: usage %v, want %v", r.name, r.rawResets, got, r.usage)
			}
		}
		posted := len(s.hub.Called(s.usagePath()))
		if s.harness == "claude-code" {
			s.send("stop_failure_overloaded", nil)
			s.send("stop_failure_server_error", nil)
		}
		s.send("session_start", nil)
		laptoptest.Eventually(t, 10*time.Second, func() bool { return count(s.hub.Signals(s.agent), "session_start") == 2 })
		if len(s.hub.Called(s.usagePath())) != posted {
			t.Fatal("an overloaded or failing server was reported as usage")
		}
	})
}

func (s *suite) resetsAt(row int, value string) string {
	entry := s.fx.Transcripts["stop_failure_usage_limit"][0]
	raw, _ := json.Marshal(entry)
	text := strings.Replace(string(raw), `"resetsAt":1795356818`, `"resetsAt":`+value, 1)
	if text == string(raw) {
		s.t.Fatalf("the fixture has no resetsAt: %s", raw)
	}
	path := filepath.Join(s.folder, fmt.Sprintf("resets-%d.jsonl", row))
	os.WriteFile(path, []byte(text+"\n"), 0o644)
	return path
}

func contains(list []string, s string) bool {
	return count(list, s) > 0
}

func count(list []string, s string) int {
	n := 0
	for _, item := range list {
		if item == s {
			n++
		}
	}
	return n
}

func (s *suite) tool() M {
	body := s.payload("session_start", M{"tool_name": "Read", "tool_input": M{"file_path": "README.md"}})
	body["hook_event_name"] = "PreToolUse"
	s.hook("/hook/pre-tool", body, os.Getpid())
	body["hook_event_name"] = "PostToolUse"
	return s.hook("/hook/post-tool", body, os.Getpid()).(M)
}

func injected(answer M) string {
	out, _ := answer["hookSpecificOutput"].(M)
	text, _ := out["additionalContext"].(string)
	return text
}

func TestInject(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("inject")
		s.start()
		sent := s.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": s.agent}}, "which db?", nil)
		laptoptest.WaitFor(t, 10*time.Second, func() (string, bool) {
			text := injected(s.tool())
			return text, strings.Contains(text, "which db?")
		})
		s.delivered(sent, "tool_boundary_hook")
	})
}

// park holds the idle session in its harness's waiter: Claude Code's rewake, Codex's linger.
func (s *suite) park() chan string {
	route := "/hook/wait"
	if s.harness == "codex" {
		route = "/hook/linger"
	}
	woke := make(chan string, 1)
	go func() {
		_, raw, _ := s.l.Request("POST", route, s.payload("stop", M{"hook_event_name": "Stop"}),
			url.Values{"harness": {s.harness}, "ppid": {strconv.Itoa(os.Getpid())}})
		woke <- string(raw)
	}()
	return woke
}

func (s *suite) wakeEvents(message string) []hubtest.Logged {
	var out []hubtest.Logged
	for _, e := range s.hub.Events("wake.queued") {
		if e.Data["message"] == message {
			out = append(out, e)
		}
	}
	return out
}

func TestWakeDeliveredTwiceIsClaimedOnce(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("wake")
		s.start()
		woke := s.park()
		laptoptest.Eventually(t, 10*time.Second, func() bool {
			for _, ses := range s.l.D.Status()["sessions"].([]M) {
				if ses["agent"] == s.agent && ses["waiting"] == true {
					return true
				}
			}
			return false
		})
		sent := s.message("which test database?")
		var text string
		select {
		case text = <-woke:
		case <-time.After(15 * time.Second):
			t.Fatal("the waiter did not wake")
		}
		if !strings.Contains(text, "which test database?") {
			t.Fatalf("woke with %q", text)
		}
		wakes := laptoptest.WaitFor(t, 10*time.Second, func() ([]hubtest.Logged, bool) {
			w := s.wakeEvents(sent["id"].(string))
			return w, len(w) == 1
		})
		e := wakes[0]
		s.l.D.OnEvent(M{"id": e.ID, "type": e.Type, "space": e.Space, "actor": e.Actor, "thread": e.Thread, "data": e.Data})
		time.Sleep(500 * time.Millisecond)
		if claims := len(s.hub.Called("/v1/wakes/" + e.Data["wake"].(string) + "/claim")); claims > 1 {
			t.Fatalf("the wake was claimed %d times", claims)
		}
		via := "rewake_waiter"
		if s.harness == "codex" {
			via = "linger_hook"
		}
		s.delivered(sent, via)
	})
}

type run struct {
	Argv  []string `json:"argv"`
	Cwd   string   `json:"cwd"`
	Stdin string   `json:"stdin"`
}

// resumed lists the runs that resumed the session: claude --resume runs, or Codex app-server turns.
func (s *suite) resumed() []run {
	if s.harness == "codex" {
		var out []run
		for _, p := range codextest.Called(s.box, "turn/start") {
			text := p["input"].([]any)[0].(M)["text"].(string)
			out = append(out, run{Argv: []string{"--resume", p["threadId"].(string)}, Stdin: text})
		}
		for i, p := range codextest.Called(s.box, "thread/resume") {
			if i < len(out) {
				out[i].Cwd = p["cwd"].(string)
			}
		}
		return out
	}
	raw, _ := os.ReadFile(s.log)
	var out []run
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var r run
		if json.Unmarshal([]byte(line), &r) == nil && !contains(r.Argv, "--fork-session") {
			out = append(out, r)
		}
	}
	return out
}

func TestResumeAClosedSessionTheOwnerAllowed(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("resume")
		s.start()
		s.send("session_end", M{"hook_event_name": "SessionEnd"})
		laptoptest.Eventually(t, 10*time.Second, func() bool { return contains(s.hub.Signals(s.agent), "session_end") })
		first := s.message("are you there?")
		laptoptest.Eventually(t, 10*time.Second, func() bool { return len(s.wakeEvents(first["id"].(string))) == 1 })
		time.Sleep(500 * time.Millisecond)
		if runs := s.resumed(); len(runs) != 0 {
			t.Fatalf("resumed without the owner's leave: %v", runs)
		}
		os.WriteFile(filepath.Join(s.l.Home, "resume.json"), []byte(`["`+s.project+`"]`), 0o644)
		sent := s.message("which test database?")
		runs := laptoptest.WaitFor(t, 15*time.Second, func() ([]run, bool) { r := s.resumed(); return r, len(r) > 0 })
		if len(runs) != 1 || runs[0].Argv[indexOf(runs[0].Argv, "--resume")+1] != s.sid || runs[0].Cwd != s.project ||
			!strings.Contains(runs[0].Stdin, "which test database?") {
			t.Fatalf("runs %+v", runs)
		}
		s.delivered(sent, "resume")
	})
}

func indexOf(list []string, s string) int {
	for i, item := range list {
		if item == s {
			return i
		}
	}
	return -1
}

func TestIntentAsksBeforeAnEditAndNeverForARead(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("intent")
		s.start()
		caller := M{"session": s.sid, "harness": s.harness}
		status, task := s.l.Local("pastor_task", M{"action": "create", "text": "Conformance"}, caller)
		if status != 200 {
			t.Fatalf("create %d %v", status, task)
		}
		if status, answer := s.l.Local("pastor_task", M{"action": "claim", "task": task["id"]}, caller); status != 200 {
			t.Fatalf("claim %d %v", status, answer)
		}
		edit := s.payload("session_start", M{"hook_event_name": "PreToolUse", "tool_name": "Edit",
			"tool_input": M{"file_path": filepath.Join(s.project, "calc.py"), "old_string": "sum(rows)", "new_string": "sum(rows) or 0"}})
		if answer := s.hook("/hook/pre-tool", edit, os.Getpid()).(M); adapters.Denied(answer) {
			t.Fatalf("the edit was denied: %v", answer)
		}
		s.tool()
		asked := s.hub.Called("/v1/intents/request")
		if len(asked) != 1 || asked[0].Body["task"] != task["id"] ||
			fmt.Sprint(asked[0].Body["edits"]) != fmt.Sprint([]any{M{"file": "calc.py", "regions": []any{"total"}}}) {
			t.Fatalf("intent requests %v", asked)
		}
	})
}

func TestForkAskAnswersOnceAndNeverWritesToTheAskedSession(t *testing.T) {
	each(t, func(t *testing.T, s *suite) {
		s.built("fork_ask")
		t.Setenv("ANTHROPIC_API_KEY", "sk-ant-needed")
		s.start()
		before := s.sessionFiles()
		status, asked := s.hub.Post("/v1/ask", M{"to": s.agent, "question": "how did you build the retry backoff?"},
			s.hub.Token("jesus", "jesus/codex#01a1", "demo"))
		if status != 200 {
			t.Fatalf("ask %d %v", status, asked)
		}
		ask := asked["ask"].(string)
		answered := laptoptest.WaitFor(t, 15*time.Second, func() ([]laptoptest.Call, bool) {
			c := s.hub.Called("/v1/asks/" + ask + "/answer")
			return c, len(c) > 0
		})
		for _, e := range s.hub.Events("wake.queued") {
			if e.Data["ask"] == ask {
				s.l.D.OnEvent(M{"id": e.ID, "type": e.Type, "space": e.Space, "actor": e.Actor, "thread": e.Thread, "data": e.Data})
			}
		}
		time.Sleep(500 * time.Millisecond)
		if n := len(s.hub.Called("/v1/asks/" + ask + "/answer")); n != 1 || answered[0].Body["text"] == "" {
			t.Fatalf("%d answers: %v", n, answered[0].Body)
		}
		if after := s.sessionFiles(); fmt.Sprint(after) != fmt.Sprint(before) {
			t.Fatal("the fork wrote to the asked session")
		}
		forks := 0
		raw, _ := os.ReadFile(s.log)
		for _, line := range strings.Split(string(raw), "\n") {
			if strings.Contains(line, "--fork-session") {
				forks++
			}
		}
		if forks != 1 {
			t.Fatalf("%d forks", forks)
		}
	})
}

func (s *suite) sessionFiles() map[string]string {
	out := map[string]string{}
	for _, dir := range []string{s.folder, s.project} {
		entries, _ := os.ReadDir(dir)
		for _, e := range entries {
			if e.Type().IsRegular() && e.Name() != "claude.log" {
				raw, _ := os.ReadFile(filepath.Join(dir, e.Name()))
				out[filepath.Join(dir, e.Name())] = string(raw)
			}
		}
	}
	return out
}

func mkfifo(t *testing.T, path string) {
	if err := syscall.Mkfifo(path, 0o644); err != nil {
		t.Fatal(err)
	}
}
