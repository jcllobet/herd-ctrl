package codex_test

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex/codextest"
)

// The Codex launcher and the app-server verbs against the fake codex: steer a running turn, start a turn in an
// idle thread, resume a closed thread in an app-server of its own. The reference left these to a later lane
// (test_codex_steer.py is a placeholder); they follow the app-server protocol codex 0.171 generates.

func TestMain(m *testing.M) {
	if len(os.Args) > 1 && os.Args[1] == "fake-codex" {
		os.Exit(codextest.Main(os.Args[2:]))
	}
	os.Exit(m.Run())
}

type bench struct {
	box, home, sock, project string
}

func newBench(t *testing.T) *bench {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	b := &bench{box: filepath.Join(root, "box"), home: filepath.Join(root, "home"), project: filepath.Join(root, "project")}
	for _, d := range []string{b.box, b.home, b.project, filepath.Join(root, "bin")} {
		os.MkdirAll(d, 0o755)
	}
	t.Setenv("PASTOR_CODEX_BIN", codextest.Stub(t, filepath.Join(root, "bin"), b.box))
	b.sock = codex.Socket(b.home)
	t.Cleanup(func() { os.Remove(b.sock) })
	return b
}

// open runs the person's Codex through the launcher and returns the thread its TUI opened.
func (b *bench) open(t *testing.T) string {
	t.Helper()
	var out, errOut bytes.Buffer
	code, err := codex.Launch(b.sock, filepath.Join(b.home, "app-server.log"), []string{"--model", "gpt-5.6"}, strings.NewReader(""), &out, &errOut)
	if err != nil || code != 0 {
		t.Fatalf("launch: %d %v %s", code, err, errOut.String())
	}
	return strings.TrimSpace(out.String())
}

func TestLaunchStartsOneAppServerAndRunsTheTUIOnIt(t *testing.T) {
	b := newBench(t)
	first, second := b.open(t), b.open(t)
	if first == "" || first == second {
		t.Fatalf("threads %q %q", first, second)
	}
	var servers, tuis int
	raw, _ := os.ReadFile(filepath.Join(b.box, "argv.jsonl"))
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		switch {
		case strings.Contains(line, `"--listen","unix://`+b.sock+`"`):
			servers++
		case strings.Contains(line, `"--remote","unix://`+b.sock+`","--model","gpt-5.6"`):
			tuis++
		}
	}
	if servers != 1 || tuis != 2 {
		t.Fatalf("%d app-servers, %d TUIs:\n%s", servers, tuis, raw)
	}
	if !codex.Live(b.sock, first) || codex.Live(b.sock, "019a-closed") {
		t.Fatal("Live is wrong about which threads the app-server holds")
	}
}

func TestWakeStartsATurnInAnIdleThreadAndFollowsItToTheEnd(t *testing.T) {
	b := newBench(t)
	thread := b.open(t)
	via, turn, err := codex.Wake(b.sock, adapters.Identity{SessionID: thread, Cwd: b.project}, "[Pastor] Message m1: which db?")
	if err != nil || via != codex.Resume {
		t.Fatalf("wake: %s %v", via, err)
	}
	var methods []string
	for event := range turn.Events {
		methods = append(methods, event["method"].(string))
	}
	if strings.Join(methods, " ") != "item/completed turn/completed" {
		t.Fatalf("events %v", methods)
	}
	started := codextest.Called(b.box, "turn/start")
	if len(started) != 1 || started[0]["threadId"] != thread || !strings.Contains(started[0]["input"].([]any)[0].(map[string]any)["text"].(string), "which db?") {
		t.Fatalf("turn/start %v", started)
	}
}

func TestWakeSteersARunningTurnWithTheMessage(t *testing.T) {
	b := newBench(t)
	thread := b.open(t)
	os.WriteFile(filepath.Join(b.box, "hold"), nil, 0o644)
	c, err := codex.Dial(b.sock)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	running, err := c.Call("turn/start", map[string]any{"threadId": thread, "input": []any{map[string]any{"type": "text", "text": "Run the tests"}}})
	if err != nil {
		t.Fatal(err)
	}
	via, turn, err := codex.Wake(b.sock, adapters.Identity{SessionID: thread, Cwd: b.project}, "[Pastor] Message m2: stop, the db moved")
	if err != nil || via != codex.Steer {
		t.Fatalf("wake: %s %v", via, err)
	}
	for range turn.Events {
		t.Fatal("a steer has no turn of its own to follow")
	}
	steered := codextest.Called(b.box, "turn/steer")
	if len(steered) != 1 || steered[0]["expectedTurnId"] != running["turn"].(map[string]any)["id"] ||
		!strings.Contains(steered[0]["input"].([]any)[0].(map[string]any)["text"].(string), "the db moved") {
		t.Fatalf("turn/steer %v", steered)
	}
}

func TestWakeResumesAClosedThreadInAnAppServerOfItsOwn(t *testing.T) {
	b := newBench(t)
	via, turn, err := codex.Wake(b.sock, adapters.Identity{SessionID: "019a-closed", Cwd: b.project}, "[Pastor] Message m3: are you there?")
	if err != nil || via != codex.Resume || turn.PID == 0 {
		t.Fatalf("wake: %s %v", via, err)
	}
	for range turn.Events {
	}
	resumed := codextest.Called(b.box, "thread/resume")
	if len(resumed) != 1 || resumed[0]["threadId"] != "019a-closed" || resumed[0]["cwd"] != b.project || resumed[0]["approvalPolicy"] != "never" {
		t.Fatalf("thread/resume %v", resumed)
	}
	raw, _ := os.ReadFile(filepath.Join(b.box, "argv.jsonl"))
	if !strings.Contains(string(raw), `{"argv":["app-server"],"cwd":"`+b.project+`"}`) {
		t.Fatalf("argv %s", raw)
	}
	if err := syscall.Kill(turn.PID, 0); err == nil {
		t.Fatal("the app-server outlived its turn")
	}
}
