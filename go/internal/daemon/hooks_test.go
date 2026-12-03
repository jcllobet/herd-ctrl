package daemon

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/client"
)

var (
	built     sync.Once
	binary    string
	buildFail error
)

// pastor builds the pastor binary once for the tests that run it as the harness and git would.
func pastor(t *testing.T) string {
	t.Helper()
	built.Do(func() {
		dir, err := os.MkdirTemp("", "pastor-bin-")
		if err != nil {
			buildFail = err
			return
		}
		binary = filepath.Join(dir, "pastor")
		out, err := exec.Command("go", "build", "-o", binary, "github.com/jcllobet/pastor-ai/go/cmd/pastor").CombinedOutput()
		if err != nil {
			buildFail = fmt.Errorf("%v: %s", err, out)
		}
	})
	if buildFail != nil {
		t.Fatal(buildFail)
	}
	return binary
}

type hookRun struct {
	code           int
	stdout, stderr string
	took           time.Duration
}

func runHook(t *testing.T, kind, url string, body any, harness, key string, extra ...string) hookRun {
	t.Helper()
	args := []string{"hook", kind, "--daemon", url}
	if harness != "" {
		args = append(args, "--harness", harness, "--key-file", key)
	}
	args = append(args, extra...)
	raw, _ := json.Marshal(body)
	if body == nil {
		raw = []byte(`{"session_id": "s"}`)
	}
	cmd := exec.Command(pastor(t), args...)
	cmd.Env = []string{"PATH=" + os.Getenv("PATH"), "PASTOR_HOME=" + t.TempDir()}
	cmd.Stdin = bytes.NewReader(raw)
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	began := time.Now()
	cmd.Run()
	return hookRun{cmd.ProcessState.ExitCode(), out.String(), errOut.String(), time.Since(began)}
}

func freePort(t *testing.T) string {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	return "http://" + ln.Addr().String()
}

var scripts = []string{"pre", "post", "linger", "rewake", "session", "stop", "statusline"}

func TestEveryHookExits0AndPrintsNothingWhenTheDaemonIsDown(t *testing.T) {
	t.Parallel()
	url := freePort(t)
	for _, kind := range scripts {
		if r := runHook(t, kind, url, nil, "", ""); r.code != 0 || r.stdout != "" || r.stderr != "" {
			t.Errorf("%s: %+v", kind, r)
		}
	}
}

func TestWithAHungDaemonTheQuickHooksGiveUpAfterOneSecondSilently(t *testing.T) {
	t.Parallel()
	hung, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer hung.Close()
	key := filepath.Join(t.TempDir(), "daemon.key")
	write(t, key, "X-Pastor-Key: k\n")
	// All five wait their own second, so they wait it together.
	var wg sync.WaitGroup
	for _, kind := range []string{"pre", "post", "session", "stop", "statusline"} {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r := runHook(t, kind, "http://"+hung.Addr().String(), nil, "codex", key)
			if r.code != 0 || r.stdout != "" || r.stderr != "" || r.took < 900*time.Millisecond || r.took > 2500*time.Millisecond {
				t.Errorf("%s: %+v", kind, r)
			}
		}()
	}
	wg.Wait()
}

func TestRewakeExits2WithTheFramedMessageOnStderr(t *testing.T) {
	t.Parallel()
	s := newSession(t, 2)
	body := M{"session_id": "cx-1", "cwd": s.folder, "hook_event_name": "Stop", "turn_id": "turn-1"}
	done := make(chan hookRun, 1)
	go func() { done <- runHook(t, "rewake", s.l.srv.URL, body, "claude-code", client.KeyPath(s.l.home)) }()
	agent := waitFor(t, 8*time.Second, func() (string, bool) { r := s.registered(); return strings.Join(r, ""), len(r) > 0 })
	eventually(t, 8*time.Second, func() bool { return slices.Contains(s.signals(agent), "waiter_open") })
	sent := s.sendTo(agent, "wake up")
	r := <-done
	if r.code != 2 || r.stdout != "" || !strings.Contains(r.stderr, "[Pastor] Message "+str(sent["id"])) {
		t.Fatalf("%+v", r)
	}
}

func TestAHookTheDaemonRefusesPrintsOneLineNamingTheKey(t *testing.T) {
	t.Parallel()
	s := newSession(t, 2)
	wrong := filepath.Join(s.folder, "wrong.key")
	write(t, wrong, "X-Pastor-Key: wrong\n")
	body := M{"session_id": "cx-1", "cwd": s.folder, "hook_event_name": "PreToolUse", "turn_id": "turn-1"}
	for _, key := range []string{wrong, filepath.Join(s.folder, "missing.key")} {
		for _, kind := range []string{"pre", "post", "session"} {
			r := runHook(t, kind, s.l.srv.URL, body, "claude-code", key)
			if r.code != 1 || r.stdout != "" || len(strings.Split(strings.TrimSpace(r.stderr), "\n")) != 1 || !strings.Contains(r.stderr, key) {
				t.Errorf("%s %s: %+v", kind, key, r)
			}
		}
	}
}

func TestTheHarnessArgumentNamesTheSessionAndItsParentPidReachesTheDaemon(t *testing.T) {
	t.Parallel()
	s := newSession(t, 2)
	body := M{"session_id": "cx-1", "cwd": s.folder, "hook_event_name": "SessionStart", "turn_id": "turn-1"}
	if r := runHook(t, "session", s.l.srv.URL, body, "codex", client.KeyPath(s.l.home)); r.code != 0 || r.stdout != "" {
		t.Fatalf("%+v", r)
	}
	agent := waitFor(t, 8*time.Second, func() (string, bool) { r := s.registered(); return strings.Join(r, ""), len(r) > 0 })
	if !strings.HasPrefix(agent, "jan/codex#") {
		t.Fatalf("agent %s", agent)
	}
	// The parent pid is what lets an MCP server's call find the session whose hook started it.
	status, answer := s.l.local("pastor_status", M{}, M{"pid": os.Getpid(), "harness": "codex"})
	if status != 200 || answer["agent"] != agent {
		t.Fatalf("a tool call from this process resolved to %v (%d)", answer["agent"], status)
	}
}

func TestTheStatusLineHookReportsUsageThenRunsThePersonsOwnCommand(t *testing.T) {
	t.Parallel()
	s := newSession(t, 2)
	resets := time.Now().Unix() + 3*3600
	body := M{"session_id": "sl-1", "cwd": s.folder, "rate_limits": M{"five_hour": M{"used_percentage": 42, "resets_at": resets}}}
	r := runHook(t, "statusline", s.l.srv.URL, body, "claude-code", client.KeyPath(s.l.home), "--command", "cat | wc -c | tr -d ' '; echo mine")
	raw, _ := json.Marshal(body)
	if r.code != 0 || r.stdout != fmt.Sprintf("%d\nmine\n", len(raw)) {
		t.Fatalf("%+v", r)
	}
	eventually(t, 8*time.Second, func() bool {
		return s.hub.Scalar(`SELECT count(*) FROM usage_accounts WHERE owner = 'jan' AND utilization = 0.42`) == int64(1)
	})
}

func TestPastorDaemonPrintsReadyAndSendStatusAndStopWorkFromATerminal(t *testing.T) {
	t.Parallel()
	f := newFixture(t)
	home := t.TempDir()
	tokens := filepath.Join(home, "tokens.json")
	raw, _ := json.Marshal(map[string]M{"jesus": {"owner": f.hub.Owner["jesus"]}})
	write(t, tokens, string(raw))
	f.token("jan", "jan/codex#01a1", "demo")
	env := []string{"PATH=" + os.Getenv("PATH"), "PASTOR_HOME=" + home, "HOME=" + home, "PASTOR_LOG=off"}
	cmd := exec.Command(pastor(t), "daemon", "--hub", f.hub.URL, "--owner", "jesus", "--token-file", tokens, "--port", "0", "--space", "demo")
	cmd.Env = env
	var out, errOut bytes.Buffer
	stdout, _ := cmd.StdoutPipe()
	cmd.Stderr = &errOut
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
	line := make([]byte, 200)
	n, _ := stdout.Read(line)
	ready := string(line[:n])
	if !strings.HasPrefix(ready, "ready http://127.0.0.1:") || !strings.Contains(ready, "owner=jesus") {
		t.Fatalf("printed %q", ready)
	}
	run := func(args ...string) hookRun {
		c := exec.Command(pastor(t), args...)
		c.Env, c.Dir = env, home
		var o, e bytes.Buffer
		c.Stdout, c.Stderr = &o, &e
		c.Run()
		return hookRun{code: c.ProcessState.ExitCode(), stdout: o.String(), stderr: e.String()}
	}
	status := run("status")
	var shown M
	json.Unmarshal([]byte(status.stdout), &shown)
	if status.code != 0 || shown["owner"] != "jesus" {
		t.Fatalf("status %+v", status)
	}
	sent := run("send", "--to", "jan", "--text", "hello Jan")
	if sent.code != 0 {
		t.Fatalf("send %+v", sent)
	}
	message := waitFor(t, 8*time.Second, func() (string, bool) {
		for _, e := range f.hub.Events("message.sent") {
			if e.Data["text"] == "hello Jan" {
				raw, _ := json.Marshal(e.Data)
				return string(raw), true
			}
		}
		return "", false
	})
	if !strings.Contains(message, `"from":"jesus/cli"`) || !strings.Contains(message, `{"id":"jan","kind":"owner"}`) {
		t.Fatalf("sent %s", message)
	}
	stopped := run("daemon", "stop")
	if stopped.code != 0 || !strings.Contains(stopped.stdout, fmt.Sprintf(`"stopped": %d`, cmd.Process.Pid)) {
		t.Fatalf("stop %+v", stopped)
	}
	done := make(chan error, 1)
	go func() { out.ReadFrom(stdout); done <- cmd.Wait() }()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("the daemon exited with %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the daemon did not stop")
	}
	if strings.Contains(ready+out.String()+errOut.String(), f.hub.Owner["jesus"]) {
		t.Fatal("the daemon printed the owner token")
	}
	if gone := run("status"); gone.code != 1 || !strings.Contains(gone.stderr, "no Pastor daemon answers") {
		t.Fatalf("status after stop %+v", gone)
	}
}

func TestSuggestionsAreListedAndDecidedWithTheOwnersOwnToken(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	s.agent("s1", "claude-code")
	status, raw := s.l.request("POST", "/suggestions", M{"action": "list", "repo": "demo"}, nil)
	if status != 200 || !strings.Contains(string(raw), "suggestions") {
		t.Fatalf("list %d %s", status, raw)
	}
	status, raw = s.l.request("POST", "/suggestions", M{"action": "decline", "id": "s_none", "reason": "we keep retries in the client"}, nil)
	calls := s.called("/v1/suggestions/s_none/decline")
	if status != 404 || len(calls) != 1 || calls[0].Agent != "jan" || calls[0].Body["reason"] != "we keep retries in the client" {
		t.Fatalf("decline %d %s %v", status, raw, calls)
	}
	if status, _ = s.l.request("POST", "/suggestions", M{"action": "approve"}, nil); status != 400 {
		t.Fatalf("an unknown action answered %d", status)
	}
}
