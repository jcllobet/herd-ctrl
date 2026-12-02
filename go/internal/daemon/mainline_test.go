package daemon

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	payments = "src/payments.py"
	source   = "def refund(amount):\n    return amount\n\n\ndef export(rows):\n    return rows\n\n\ndef helper():\n    return 1\n"
)

func editCall(old, updated, path string) M {
	return M{"tool_name": "Edit", "tool_input": M{"file_path": path, "old_string": old, "new_string": updated}}
}

// mainline is the reference's MainlineCase: Jesús's checkout and daemon, and Jan's own clone and daemon, on one
// origin, with src/payments.py on main.
type mainline struct {
	*held
	jan   *laptop
	other string
}

func newMainline(t *testing.T) *mainline {
	h := newHeldSettings(t, map[string]string{"PASTOR_PARK_S": "1"}, Options{})
	write(t, filepath.Join(h.repo, payments), source)
	git(t, h.repo, "add", payments)
	git(t, h.repo, "commit", "-q", "-m", "payments")
	git(t, h.repo, "push", "-q", "origin", "HEAD:main")
	m := &mainline{held: h, other: filepath.Join(h.folder, "other")}
	git(t, h.folder, "clone", "-q", h.origin, m.other)
	git(t, m.other, "config", "user.name", "Jan")
	git(t, m.other, "config", "user.email", "jan@example.com")
	m.jan = h.laptop("jan", filepath.Join(h.folder, "jan-home"), space, 1)
	return m
}

// tool runs a pre-tool hook for a session in cwd and returns the refusal, or "".
func (m *mainline) tool(l *laptop, sid, cwd string, call M) string {
	body := m.payload(sid, "session_start", M{"cwd": cwd, "hook_event_name": "PreToolUse"})
	for k, v := range call {
		body[k] = v
	}
	return denial(l.hook("/hook/pre-tool", body, "claude-code", "ppid", fmt.Sprint(os.Getpid())))
}

func (m *mainline) intents() []string {
	_, body := m.hub.Get("/v1/intents?repo="+space, m.hub.Owner["jesus"])
	var out []string
	for _, i := range list(body["intents"]) {
		out = append(out, str(obj(i)["region"])+" "+str(obj(i)["holder"]))
	}
	slices.Sort(out)
	return out
}

func (m *mainline) replace(root, old, updated string) {
	path := filepath.Join(root, payments)
	raw, _ := os.ReadFile(path)
	write(m.t, path, strings.Replace(string(raw), old, updated, 1))
}

func duties(l *laptop) {
	l.d.work.Ask(func() (any, error) { l.d.work.Duties(); return nil, nil })
}

func TestEachEditAsksForItsRegionAndAReadNeverAsks(t *testing.T) {
	m := newMainline(t)
	jesus, other := AgentID("jesus", "claude-code", "s-a"), AgentID("jesus", "claude-code", "s-b")
	path := filepath.Join(m.repo, payments)
	first := m.hold("s-a", 0)
	m.hold("s-b", 0)
	refund := editCall("    return amount\n", "    return -amount\n", path)
	tool := func(sid string, call M) string { return m.tool(m.l, sid, m.repo, call) }
	if r := tool("s-a", refund); r != "" {
		t.Fatalf("s-a refused: %s", r)
	}
	if r := tool("s-b", refund); !strings.Contains(r, fmt.Sprintf(`task %s "Task for s-a" (%s)`, first, jesus)) {
		t.Fatalf("s-b: %s", r)
	}
	if r := tool("s-b", editCall("    return rows\n", "    return list(rows)\n", path)); r != "" {
		t.Fatalf("export refused: %s", r)
	}
	if r := tool("s-b", editCall("absent", "x", path)); !strings.Contains(r, "task "+first) {
		t.Fatalf("an edit that does not apply claims the whole file: %s", r)
	}
	readme := filepath.Join(m.repo, "README.md")
	if r := tool("s-b", editCall("absent", "x", readme)); r != "" {
		t.Fatalf("readme: %s", r)
	}
	if r := tool("s-a", editCall("payments", "refunds", readme)); !strings.Contains(r, "README.md#* is held by task") {
		t.Fatalf("readme for s-a: %s", r)
	}
	held := m.intents()
	if r := tool("s-b", M{"tool_name": "Read", "tool_input": M{"file_path": path}}); r != "" {
		t.Fatal(r)
	}
	if r := tool("s-b", M{"tool_name": "Bash", "tool_input": M{"command": "sed -i '' s/a/b/ " + path}}); r != "" {
		t.Fatal(r)
	}
	m.hookAs("s-c", "session_start", "/hook/session", nil)
	if r := tool("s-c", refund); !strings.Contains(r, "task "+first) {
		t.Fatalf("a session without a task: %s", r)
	}
	if r := tool("s-c", editCall("    return 1\n", "    return 2\n", path)); r != "" {
		t.Fatalf("a free region: %s", r)
	}
	if got := m.intents(); !slices.Equal(got, held) || !slices.Equal(held, []string{"* " + other, "export " + other, "refund " + jesus}) {
		t.Fatalf("intents %v, then %v", held, got)
	}
	if status, answer := m.l.local("pastor_task", M{"action": "pause", "task": first}, caller("s-a")); status != 200 {
		t.Fatalf("pause %d %v", status, answer)
	}
	m.tickAt(platform.NowMS() + 1500)
	if status, answer := m.l.local("pastor_task", M{"action": "claim", "task": first}, caller("s-b")); status != 200 {
		t.Fatalf("claim %d %v", status, answer)
	}
	for attempt := 0; attempt < 2; attempt++ {
		if r := tool("s-a", refund); !strings.Contains(r, fmt.Sprintf("task %s moved to %s", first, other)) {
			t.Fatalf("attempt %d: %s", attempt, r)
		}
		m.l.idle()
	}
	if r := tool("s-a", editCall("    return 1\n", "    return 2\n", path)); r != "" {
		t.Fatalf("helper: %s", r)
	}
}

func TestAnIntentIsReleasedOnlyOnceItsCommitIsOnOriginMainAndTheNextHolderPullsFirst(t *testing.T) {
	m := newMainline(t)
	jesus, jan := AgentID("jesus", "claude-code", "s-a"), AgentID("jan", "claude-code", "s-j")
	task := m.hold("s-a", 0)
	if r := m.tool(m.l, "s-a", m.repo, editCall("    return amount\n", "    return -amount\n", filepath.Join(m.repo, payments))); r != "" {
		t.Fatal(r)
	}
	m.replace(m.repo, "    return amount\n", "    return -amount\n")
	git(t, m.repo, "commit", "-q", "-am", "refund negates")
	duties(m.l)
	if got := m.intents(); !slices.Equal(got, []string{"refund " + jesus}) {
		t.Fatalf("intents %v", got)
	}
	m.replace(m.repo, "    return -amount\n", "    return -abs(amount)\n")
	git(t, m.repo, "push", "-q", "origin", "HEAD:main")
	duties(m.l)
	if got := m.intents(); !slices.Equal(got, []string{"refund " + jesus}) {
		t.Fatalf("released while the work tree still changes it: %v", got)
	}
	complete := func() (int, M) {
		return m.l.local("pastor_task", M{"action": "complete", "task": task, "text": "done"}, caller("s-a"))
	}
	if status, refused := complete(); status != 409 || !strings.Contains(str(refused["message"]), payments+"#refund") {
		t.Fatalf("%d %v", status, refused)
	}
	git(t, m.repo, "stash", "-q")
	if status, refused := complete(); status != 409 {
		t.Fatalf("a stash is not on main either: %d %v", status, refused)
	}
	git(t, m.repo, "stash", "pop", "-q")
	git(t, m.repo, "commit", "-q", "-am", "refund is never positive")
	git(t, m.repo, "push", "-q", "origin", "HEAD:main")
	duties(m.l)
	if got := m.intents(); len(got) != 0 {
		t.Fatalf("intents %v", got)
	}
	m.jan.hook("/hook/session", m.payload("s-j", "session_start", M{"cwd": m.other}), "claude-code", "ppid", fmt.Sprint(os.Getpid()))
	status, created := m.jan.local("pastor_task", M{"action": "create", "text": "Refund in cents"}, caller("s-j"))
	if status != 200 {
		t.Fatalf("create %d %v", status, created)
	}
	if status, answer := m.jan.local("pastor_task", M{"action": "claim", "task": created["id"]}, caller("s-j")); status != 200 {
		t.Fatalf("claim %d %v", status, answer)
	}
	cents := editCall("    return amount\n", "    return amount * 100\n", filepath.Join(m.other, payments))
	if r := m.tool(m.jan, "s-j", m.other, cents); !strings.Contains(r, "pull first") {
		t.Fatalf("not told to pull: %q", r)
	}
	if got := m.intents(); !slices.Equal(got, []string{"refund " + jan}) {
		t.Fatalf("intents %v", got)
	}
	git(t, m.other, "pull", "-q", "--rebase", "origin", "main")
	later := editCall("    return -abs(amount)\n", "    return -abs(amount) * 100\n", filepath.Join(m.other, payments))
	if r := m.tool(m.jan, "s-j", m.other, later); r != "" {
		t.Fatalf("after the pull: %s", r)
	}
}

// Landing is a fact about the repository, not about the holder's session: the session closes with the change
// already on origin/main, so the task pauses and its regions park, and the daemon that paused it keeps
// watching the checkout and releases them for the next agent.
func TestTheDaemonReleasesTheParkedRegionsOfATaskItPaused(t *testing.T) {
	m := newMainline(t)
	task := m.hold("s-a", 0)
	if r := m.tool(m.l, "s-a", m.repo, editCall("    return amount\n", "    return -amount\n", filepath.Join(m.repo, payments))); r != "" {
		t.Fatal(r)
	}
	m.replace(m.repo, "    return amount\n", "    return -amount\n")
	git(t, m.repo, "commit", "-q", "-am", "refund negates")
	m.hookAs("s-a", "session_end", "/hook/session", nil)
	waitFor(t, 20*time.Second, func() (M, bool) { p := obj(m.task(task)["paused"]); return p, p != nil })
	if got := m.intents(); !slices.Equal(got, []string{"refund " + AgentID("jesus", "claude-code", "s-a")}) {
		t.Fatalf("intents %v", got)
	}
	git(t, m.repo, "push", "-q", "origin", "HEAD:main")
	eventually(t, 10*time.Second, func() bool { return len(m.intents()) == 0 })
	git(t, m.other, "pull", "-q", "--rebase", "origin", "main")
	m.jan.hook("/hook/session", m.payload("s-j", "session_start", M{"cwd": m.other}), "claude-code", "ppid", fmt.Sprint(os.Getpid()))
	_, created := m.jan.local("pastor_task", M{"action": "create", "text": "Refund in cents"}, caller("s-j"))
	if status, answer := m.jan.local("pastor_task", M{"action": "claim", "task": created["id"]}, caller("s-j")); status != 200 {
		t.Fatalf("claim %d %v", status, answer)
	}
	cents := editCall("    return -amount\n", "    return -amount * 100\n", filepath.Join(m.other, payments))
	if r := m.tool(m.jan, "s-j", m.other, cents); r != "" {
		t.Fatalf("jan is still blocked on a region that landed: %s", r)
	}
}

// The owner's next session carries on the task their last one paused, from this laptop's tools, and the
// regions the pause parked follow it.
func TestTheOwnersNextSessionResumesThePausedTaskAndEditsItsRegions(t *testing.T) {
	m := newMainline(t)
	task := m.hold("s-a", 0)
	path := filepath.Join(m.repo, payments)
	if r := m.tool(m.l, "s-a", m.repo, editCall("    return amount\n", "    return -amount\n", path)); r != "" {
		t.Fatal(r)
	}
	m.hookAs("s-a", "session_end", "/hook/session", nil)
	waitFor(t, 20*time.Second, func() (M, bool) { p := obj(m.task(task)["paused"]); return p, p != nil })
	m.hookAs("s-b", "session_start", "/hook/session", nil)
	status, back := m.l.local("pastor_task", M{"action": "resume", "task": task}, caller("s-b"))
	if status != 200 || str(obj(back["task"])["state"]) != "working" {
		t.Fatalf("resume %d %v", status, back)
	}
	next := AgentID("jesus", "claude-code", "s-b")
	if got := m.intents(); !slices.Equal(got, []string{"refund " + next}) {
		t.Fatalf("intents %v", got)
	}
	m.replace(m.repo, "    return amount\n", "    return -amount\n")
	if r := m.tool(m.l, "s-b", m.repo, editCall("    return -amount\n", "    return 0 - amount\n", path)); r != "" {
		t.Fatalf("the session that resumed it cannot edit: %s", r)
	}
}

// installPrePush points a checkout's git pre-push hook at pastor pre-push for one daemon.
func installPrePush(t *testing.T, root string, l *laptop) {
	hook := filepath.Join(root, ".git", "hooks", "pre-push")
	write(t, hook, fmt.Sprintf("#!/bin/sh\nexec %q pre-push --daemon %q --key-file %q \"$@\"\n", pastor(t), l.srv.URL, client.KeyPath(l.home)))
	os.Chmod(hook, 0o755)
}

func (m *mainline) push(root, old, updated string, force bool) (bool, string) {
	git(m.t, root, "fetch", "-q", "origin")
	git(m.t, root, "reset", "-q", "--hard", "origin/main")
	m.replace(root, old, updated)
	git(m.t, root, "commit", "-q", "-am", "change")
	return m.pushNow(root, force)
}

func (m *mainline) pushNow(root string, force bool) (bool, string) {
	args := []string{"push", "origin", "HEAD:main"}
	if force {
		args = []string{"push", "--force", "origin", "HEAD:main"}
	}
	cmd := exec.Command("git", args...)
	cmd.Dir = root
	out, err := cmd.CombinedOutput()
	return err == nil, string(out)
}

func TestAPushToMainIsRefusedWhenItChangesAnotherTasksRegionOrAFormerControllersWork(t *testing.T) {
	m := newMainline(t)
	installPrePush(t, m.other, m.jan)
	installPrePush(t, m.repo, m.l)
	task := m.hold("s-a", 0)
	if r := m.tool(m.l, "s-a", m.repo, editCall("    return amount\n", "    return -amount\n", filepath.Join(m.repo, payments))); r != "" {
		t.Fatal(r)
	}
	m.jan.hook("/hook/session", m.payload("s-j", "session_start", M{"cwd": m.other}), "claude-code", "ppid", fmt.Sprint(os.Getpid()))
	ok, out := m.push(m.other, "    return amount\n", "    return amount * 100\n", false)
	if ok || !strings.Contains(out, fmt.Sprintf(`%s#refund is held by task %s "Task for s-a"`, payments, task)) {
		t.Fatalf("pushed %v: %s", ok, out)
	}
	if ok, out := m.push(m.other, "    return rows\n", "    return list(rows)\n", false); !ok {
		t.Fatalf("a free region was refused: %s", out)
	}
	if ok, out := m.push(m.repo, "    return amount\n", "    return -amount\n", false); !ok {
		t.Fatalf("the holder was refused: %s", out)
	}
	m.replace(m.other, "    return 1\n", "    return 2\n")
	git(t, m.other, "commit", "-q", "-am", "helper")
	if ok, out := m.pushNow(m.other, true); ok || !strings.Contains(out, "remove commits") {
		t.Fatalf("forced %v: %s", ok, out)
	}
	if status, _ := m.l.local("pastor_task", M{"action": "pause", "task": task}, caller("s-a")); status != 200 {
		t.Fatal("pause")
	}
	m.tickAt(platform.NowMS() + 1500)
	if status, answer := m.jan.local("pastor_task", M{"action": "claim", "task": task}, caller("s-j")); status != 200 {
		t.Fatalf("claim %d %v", status, answer)
	}
	moved := fmt.Sprintf("task %s moved to %s", task, AgentID("jan", "claude-code", "s-j"))
	if r := m.tool(m.l, "s-a", m.repo, editCall("    return -amount\n", "    return 0\n", filepath.Join(m.repo, payments))); !strings.Contains(r, moved) {
		t.Fatalf("edit: %s", r)
	}
	m.l.idle()
	_, fresh := m.l.local("pastor_task", M{"action": "create", "text": "Another task"}, caller("s-a"))
	if status, _ := m.l.local("pastor_task", M{"action": "claim", "task": fresh["id"]}, caller("s-a")); status != 200 {
		t.Fatal("claim another")
	}
	if ok, out := m.push(m.repo, "    return -amount\n", "    return 0 - amount\n", false); ok || !strings.Contains(out, moved) {
		t.Fatalf("former controller pushed %v: %s", ok, out)
	}
	if status, done := m.jan.local("pastor_task", M{"action": "complete", "task": task, "text": "done"}, caller("s-j")); status != 200 {
		t.Fatalf("complete %d %v", status, done)
	}
	if ok, out := m.push(m.repo, "    return -amount\n", "    return 0 - amount\n", false); !ok {
		t.Fatalf("after the task ended: %s", out)
	}
}

func TestAPushIsUncheckedWhenTheDaemonIsDown(t *testing.T) {
	m := newMainline(t)
	installPrePush(t, m.other, m.jan)
	m.jan.close()
	time.Sleep(50 * time.Millisecond)
	if ok, out := m.push(m.other, "    return rows\n", "    return list(rows)\n", false); !ok || !strings.Contains(out, "goes ahead unchecked") {
		t.Fatalf("pushed %v: %s", ok, out)
	}
}
