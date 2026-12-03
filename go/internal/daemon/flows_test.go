package daemon

import (
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const space = "github.com/acme/payments"

// held is the reference's HeldCase: a real hub, a bare origin and Jesús's checkout of it, and Jesús's daemon.
type held struct {
	*fixture
	o                    Options
	l                    *laptop
	folder, origin, repo string
	payloads             map[string]M
	transcripts          map[string][]any
}

// newHeld is the standard case: the hub's task lease and work slice are the package's own, set once in TestMain,
// so a test that uses this may run in parallel.
func newHeld(t *testing.T) *held { return newHeldWith(t, Options{}) }

// newHeldSettings is for a test that needs its own hub settings: the hub reads them from the environment, so
// such a test sets them for the whole process and cannot run in parallel.
func newHeldSettings(t *testing.T, settings map[string]string, o Options) *held {
	for name, value := range settings {
		t.Setenv(name, value)
	}
	return newHeldWith(t, o)
}

func newHeldWith(t *testing.T, o Options) *held {
	f := newFixture(t)
	folder, _ := filepath.EvalSymlinks(t.TempDir())
	h := &held{fixture: f, folder: folder, origin: filepath.Join(folder, "origin.git"), repo: filepath.Join(folder, "repo")}
	git(t, folder, "init", "-q", "--bare", "-b", "main", h.origin)
	git(t, folder, "clone", "-q", h.origin, h.repo)
	git(t, h.repo, "config", "user.name", "Jesus")
	git(t, h.repo, "config", "user.email", "jesus@example.com")
	write(t, filepath.Join(h.repo, "README.md"), "payments\n")
	git(t, h.repo, "add", "README.md")
	git(t, h.repo, "commit", "-q", "-m", "start")
	git(t, h.repo, "push", "-q", "origin", "HEAD:main")
	o.Space, o.LingerS = space, 1
	h.o = o
	h.l = f.laptopWith("jesus", filepath.Join(folder, "home"), o)
	raw, err := os.ReadFile("testdata/claude_code.json")
	if err != nil {
		t.Fatal(err)
	}
	var fixtures struct {
		Payloads    map[string]M     `json:"payloads"`
		Transcripts map[string][]any `json:"transcripts"`
	}
	json.Unmarshal(raw, &fixtures)
	h.payloads, h.transcripts = fixtures.Payloads, fixtures.Transcripts
	return h
}

func (h *held) payload(sid, name string, changes M) M {
	body := M{}
	for k, v := range h.payloads[name] {
		if k != "recorded" {
			body[k] = v
		}
	}
	transcript := filepath.Join(h.folder, sid+".jsonl")
	var b strings.Builder
	for _, line := range h.transcripts[name] {
		raw, _ := json.Marshal(line)
		b.Write(append(raw, '\n'))
	}
	os.WriteFile(transcript, []byte(b.String()), 0o644)
	body["session_id"], body["cwd"], body["transcript_path"] = sid, h.repo, transcript
	for k, v := range changes {
		body[k] = v
	}
	return body
}

func (h *held) hookOn(l *laptop, sid, name, route string, ppid int, changes M) any {
	if ppid == 0 {
		ppid = os.Getpid()
	}
	return l.hook(route, h.payload(sid, name, changes), "claude-code", "ppid", strconv.Itoa(ppid))
}

func (h *held) hookAs(sid, name, route string, changes M) any {
	return h.hookOn(h.l, sid, name, route, 0, changes)
}

func caller(sid string) M { return M{"session": sid, "harness": "claude-code"} }

func (h *held) hold(sid string, ppid int) string {
	h.t.Helper()
	h.hookOn(h.l, sid, "session_start", "/hook/session", ppid, nil)
	status, task := h.l.local("pastor_task", M{"action": "create", "text": "Task for " + sid}, caller(sid))
	if status != 200 {
		h.t.Fatalf("create %d %v", status, task)
	}
	if status, answer := h.l.local("pastor_task", M{"action": "claim", "task": task["id"]}, caller(sid)); status != 200 {
		h.t.Fatalf("claim %d %v", status, answer)
	}
	return str(task["id"])
}

func (h *held) edit(sid, path, text string, ppid int) {
	write(h.t, filepath.Join(h.repo, path), text)
	h.hookOn(h.l, sid, "session_start", "/hook/post-tool", ppid, M{"hook_event_name": "PostToolUse", "tool_name": "Write",
		"tool_input": M{"file_path": filepath.Join(h.repo, path), "content": text}})
}

func (h *held) task(task string) M {
	status, body := h.hub.Get("/v1/tasks/"+task, h.hub.Owner["jesus"])
	if status != 200 {
		h.t.Fatalf("task %d %v", status, body)
	}
	return body
}

func (h *held) records(task string) []any {
	status, body := h.hub.Get("/v1/tasks/"+task+"/records", h.hub.Owner["jesus"])
	if status != 200 {
		h.t.Fatalf("records %d %v", status, body)
	}
	return list(body["records"])
}

func (h *held) ref(task string) string {
	cmd := exec.Command("git", "rev-parse", "-q", "--verify", "refs/pastor/work/"+task)
	cmd.Dir = h.origin
	out, _ := cmd.Output()
	return strings.TrimSpace(string(out))
}

// tickAt runs the hub's ticks as if at ms.
func (h *held) tickAt(ms int64) {
	clock := platform.SetFakeClock(ms)
	h.hub.Tick()
	clock.Stop()
}

func last(records []any) M { return obj(records[len(records)-1]) }

func TestEachWayAHeldTaskStopsPausesItWithItsReasonAndSavedWork(t *testing.T) {
	t.Parallel()
	h := newHeld(t)
	usageLimit := int64(1795356818000)
	passingThenLimited := func(sid, task string) {
		h.hookAs(sid, "stop_failure_overloaded", "/hook/session", nil)
		h.hookAs(sid, "stop_failure_usage_limit", "/hook/session", nil)
	}
	resetTooFar := func(sid, task string) {
		saved := h.transcripts["stop_failure_usage_limit"]
		entry := obj(saved[0])
		copied, _ := json.Marshal(entry)
		var far M
		json.Unmarshal(copied, &far)
		obj(obj(far["apiErrorParams"])["rate_limit_info"])["resetsAt"] = 99999999999999999999.0
		h.transcripts["stop_failure_usage_limit"] = []any{far}
		h.hookAs(sid, "stop_failure_usage_limit", "/hook/session", nil)
		h.transcripts["stop_failure_usage_limit"] = saved
	}
	stopTwice := func(sid, task string) {
		if text := h.hookAs(sid, "stop", "/hook/wait", nil).(string); !strings.Contains(text, "Check in now") {
			t.Fatalf("first stop said %q", text)
		}
		h.l.background("/hook/wait", h.payload(sid, "stop", nil), "claude-code")
	}
	brokenThenLimited := func(sid, task string) {
		if status, answer := h.l.local("pastor_task", M{"action": "checkin", "task": task, "text": "half"}, caller(sid)); status != 200 {
			t.Fatalf("checkin %d %v", status, answer)
		}
		write(t, filepath.Join(h.repo, ".git", "HEAD"), "ref: refs/heads/gone\n")
		h.hookAs(sid, "stop_failure_usage_limit", "/hook/session", nil)
	}
	table := []struct {
		reason string
		stop   func(sid, task string)
		resets *int64
	}{
		{"usage_limit", passingThenLimited, &usageLimit},
		{"usage_limit", resetTooFar, nil},
		{"rate_limit", func(sid, _ string) { h.hookAs(sid, "stop_failure_rate_limit", "/hook/session", nil) }, nil},
		{"session_closed", func(sid, _ string) { h.hookAs(sid, "session_end", "/hook/session", nil) }, nil},
		{"stopped", stopTwice, nil},
		{"usage_limit", brokenThenLimited, &usageLimit},
	}
	var record M
	for row, c := range table {
		record = h.stops(fmt.Sprintf("s-%d-%s", row, c.reason), c.reason, c.resets, c.stop)
	}
	if !strings.Contains(str(record["note"]), "could not take a new snapshot") {
		t.Fatalf("note %q", record["note"])
	}
	_, presence := h.hub.GetList("/v1/presence?space="+url.QueryEscape(space), h.hub.Frontend["jesus"])
	limited := 0
	for _, p := range presence {
		if strings.Contains(str(p["handle"]), "#") && p["state"] == "limited" {
			limited++
		}
	}
	if limited != 4 {
		t.Fatalf("%d sessions limited: %v", limited, presence)
	}
}

// TestAHeldTaskWhoseAgentWentQuietIsPausedAsStalled has its own work slice: a claim's slice is at least a
// second, and a task stalls after two of them, so the hub must hand out a short one.
func TestAHeldTaskWhoseAgentWentQuietIsPausedAsStalled(t *testing.T) {
	h := newHeldSettings(t, map[string]string{"PASTOR_SLICE_S": "0.4"}, Options{})
	h.stops("s-stalled", "stalled", nil, func(sid, _ string) { h.hookAs(sid, "user_prompt_submit", "/hook/session", nil) })
}

// stops holds a task for a new session, edits one file, stops the session the given way and returns the work
// record of the pause, once the hub shows the task paused with reason.
func (h *held) stops(sid, reason string, resets *int64, stop func(sid, task string)) M {
	h.t.Helper()
	task := h.hold(sid, 0)
	h.edit(sid, sid+".py", fmt.Sprintf("reason = %q\nsession = %q\n", reason, sid), 0)
	stop(sid, task)
	paused := waitFor(h.t, 20*time.Second, func() (M, bool) { p := obj(h.task(task)["paused"]); return p, p != nil })
	at, _ := num(paused["resets_at_ms"])
	if paused["reason"] != reason || (resets == nil) != (paused["resets_at_ms"] == nil) || resets != nil && at != *resets {
		h.t.Fatalf("%s: paused %v", sid, paused)
	}
	record := last(h.records(task))
	if record["kind"] != "paused" || record["reason"] != reason {
		h.t.Fatalf("%s: record %v", sid, record)
	}
	files := list(record["files"])
	if len(files) != 1 || obj(files[0])["path"] != sid+".py" {
		h.t.Fatalf("%s: files %v", sid, files)
	}
	if h.ref(task) != obj(record["snapshot"])["commit"] {
		h.t.Fatalf("%s: origin has %s, record %v", sid, h.ref(task), record["snapshot"])
	}
	return record
}

func TestTheDaemonRenewsTheLeaseWhileTheSessionLivesAndItLapsesOnceTheSessionIsGone(t *testing.T) {
	h := newHeldSettings(t, map[string]string{"PASTOR_TASK_LEASE_S": "1"}, Options{})
	life := exec.Command("sleep", "60")
	life.Start()
	t.Cleanup(func() { life.Process.Kill(); life.Wait() })
	task := h.hold("s-lease", life.Process.Pid)
	h.edit("s-lease", "lease.py", "lease = 1\n", life.Process.Pid)
	time.Sleep(1500 * time.Millisecond)
	h.hub.Tick()
	if state := h.task(task)["state"]; state != "working" {
		t.Fatalf("state %v", state)
	}
	life.Process.Kill()
	life.Wait()
	time.Sleep(1500 * time.Millisecond)
	h.hub.Tick()
	if reason := obj(h.task(task)["paused"])["reason"]; reason != "lease_lapsed" {
		t.Fatalf("paused %v", h.task(task)["paused"])
	}
	if obj(last(h.records(task))["snapshot"])["commit"] != h.ref(task) {
		t.Fatal("the lapsed record does not name the pushed snapshot")
	}
}

func TestUsagePastTheLineTellsTheAgentOnceDeniesItsEditsAfterTheGraceAndPausesItAtStop(t *testing.T) {
	t.Parallel()
	h := newHeldWith(t, Options{GraceTools: 2})
	resets := time.Now().Unix() + 3*3600
	statusLine := M{"rate_limits": M{"five_hour": M{"used_percentage": 92, "resets_at": resets},
		"seven_day": M{"used_percentage": 20, "resets_at": resets + 86400}}}
	sid := "s-low"
	task := h.hold(sid, 0)
	h.edit(sid, "refunds.py", "def refund(amount):\n    return amount\n", 0)
	for i := 0; i < 2; i++ {
		h.hookAs(sid, "session_start", "/hook/statusline", statusLine)
	}
	var said []string
	for i := 0; i < 2; i++ {
		raw, _ := json.Marshal(h.hookAs(sid, "session_start", "/hook/post-tool", M{"hook_event_name": "PostToolUse",
			"tool_name": "Read", "tool_input": M{}}))
		said = append(said, string(raw))
	}
	if strings.Count(said[0], "Your usage is at 92% of the 5-hour window") != 1 || strings.Contains(said[1], "Your usage is at") {
		t.Fatalf("told %v", said)
	}
	if !strings.Contains(said[0], "From your owner's Pastor daemon on this laptop") || strings.Contains(said[0], "PASTOR_DATA") {
		t.Fatalf("framed %q", said[0])
	}
	eventually(t, 8*time.Second, func() bool {
		return h.hub.Scalar(`SELECT count(*) FROM usage_accounts WHERE owner = 'jesus' AND state = 'low' AND utilization = 0.92`) == int64(1)
	})
	var denied []bool
	for n := 0; n < 3; n++ {
		reply := h.hookAs(sid, "session_start", "/hook/pre-tool", M{"hook_event_name": "PreToolUse", "tool_name": "Write",
			"tool_input": M{"file_path": filepath.Join(h.repo, fmt.Sprintf("later_%d.py", n)), "content": "x = 1\n"}})
		denied = append(denied, strings.Contains(denial(reply), "Usage low: check in and pause task"))
	}
	if !slices.Equal(denied, []bool{false, false, true}) {
		t.Fatalf("denied %v", denied)
	}
	h.l.background("/hook/wait", h.payload(sid, "stop", nil), "claude-code")
	paused := waitFor(t, 20*time.Second, func() (M, bool) { p := obj(h.task(task)["paused"]); return p, p != nil })
	if at, _ := num(paused["resets_at_ms"]); paused["reason"] != "usage_low" || at != resets*1000 {
		t.Fatalf("paused %v", paused)
	}
}

// This one waits for a real reset two seconds out, so it runs alone: under a loaded parallel batch the pause
// can take longer to register than the reset it is waiting for.
func TestAnAgentPausedForUsageIsWokenWhenItResetsAndHoldsItsTaskAgain(t *testing.T) {
	h := newHeld(t)
	sid := "s-resume"
	task := h.hold(sid, 0)
	h.edit(sid, "refunds.py", "def refund(amount):\n    return amount\n", 0)
	resetsAt := time.Now().Unix() + 2
	entry := obj(h.transcripts["stop_failure_usage_limit"][0])
	obj(obj(entry["apiErrorParams"])["rate_limit_info"])["resetsAt"] = float64(resetsAt)
	h.hookAs(sid, "stop_failure_usage_limit", "/hook/session", nil)
	woke := h.l.background("/hook/wait", h.payload(sid, "stop_failure_usage_limit", nil), "claude-code")
	paused := waitFor(t, 20*time.Second, func() (M, bool) { p := obj(h.task(task)["paused"]); return p, p != nil })
	if paused["reason"] != "usage_limit" {
		t.Fatalf("paused %v", paused)
	}
	h.hub.Tick()
	if h.task(task)["state"] != "paused" {
		t.Fatal("resumed before the reset")
	}
	time.Sleep(time.Until(time.Unix(resetsAt, 0)) + 100*time.Millisecond)
	h.hub.Tick()
	h.hub.Tick()
	select {
	case text := <-woke:
		if !strings.Contains(text.(string), "task "+task+" is yours again") {
			t.Fatalf("woke with %q", text)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("the waiter never woke")
	}
	shown := h.task(task)
	if shown["state"] != "working" || !strings.HasPrefix(str(shown["controller"]), "jesus/claude-code#") {
		t.Fatalf("task %v", shown)
	}
}

func TestEditsAfterTheTaskMovedOnArePostedAsLateWorkAndNeverPushed(t *testing.T) {
	t.Parallel()
	for _, restart := range []bool{false, true} {
		t.Run(fmt.Sprint(restart), func(t *testing.T) {
			h := newHeldWith(t, Options{Snapshot: 500 * time.Millisecond})
			sid, path := fmt.Sprintf("s-late-%v", restart), fmt.Sprintf("refunds_%v.py", restart)
			life := exec.Command("sleep", "60")
			life.Start()
			t.Cleanup(func() { life.Process.Kill(); life.Wait() })
			task := h.hold(sid, life.Process.Pid)
			name := strings.TrimSuffix(path, ".py")
			h.edit(sid, path, "def refund(amount):\n    return amount\n\n\n"+name+" = True\n", life.Process.Pid)
			pushed := waitFor(t, 20*time.Second, func() (string, bool) { r := h.ref(task); return r, r != "" })
			if restart {
				h.l.close()
			}
			if status, answer := h.hub.Post("/v1/tasks/"+task+"/cancel", M{"reason": "elsewhere"}, h.hub.Owner["jesus"]); status != 200 {
				t.Fatalf("cancel %d %v", status, answer)
			}
			lateText := "def refund(amount):\n    assert amount > 0\n    return amount\n\n\n" + name + " = True\n"
			if restart {
				write(t, filepath.Join(h.repo, path), lateText)
				life.Process.Kill()
				life.Wait()
				h.l = h.laptopWith("jesus", h.l.home, h.o)
			} else {
				h.edit(sid, path, lateText, life.Process.Pid)
			}
			late := waitFor(t, 20*time.Second, func() (M, bool) {
				for _, r := range h.records(task) {
					if obj(r)["kind"] == "late_work" {
						return obj(r), true
					}
				}
				return nil, false
			})
			files := list(late["files"])
			if len(files) != 1 || obj(files[0])["path"] != path || late["snapshot"] != nil ||
				!strings.Contains(str(late["diff"]), "+    assert amount > 0") {
				t.Fatalf("late work %v", late)
			}
			if h.ref(task) != pushed {
				t.Fatal("late work was pushed")
			}
		})
	}
}

func TestAFailedPushIsRetriedAndARecordNamesTheLastGoodSnapshot(t *testing.T) {
	t.Parallel()
	h := newHeldWith(t, Options{Snapshot: 500 * time.Millisecond, Retry: 200 * time.Millisecond})
	task := h.hold("s-retry", 0)
	h.edit("s-retry", "retry.py", "step = 1\n", 0)
	good := waitFor(t, 20*time.Second, func() (string, bool) { r := h.ref(task); return r, r != "" })
	os.Rename(h.origin, h.origin+".away")
	h.edit("s-retry", "retry.py", "step = 2\n", 0)
	if status, answer := h.l.local("pastor_task", M{"action": "checkin", "task": task, "text": "half"}, caller("s-retry")); status != 200 {
		t.Fatalf("checkin %d %v", status, answer)
	}
	if obj(last(h.records(task))["snapshot"])["commit"] != good {
		t.Fatalf("record %v", last(h.records(task))["snapshot"])
	}
	os.Rename(h.origin+".away", h.origin)
	newer := waitFor(t, 20*time.Second, func() (string, bool) { r := h.ref(task); return r, r != "" && r != good })
	if git(t, h.origin, "show", newer+":retry.py") != "step = 2" {
		t.Fatal("the retried snapshot is not the newer work")
	}
}

// A check-in covers the turns after it until the agent edits again: ending those turns neither asks again nor
// pauses the task.
func TestACheckInLastsUntilTheNextEdit(t *testing.T) {
	t.Parallel()
	h := newHeld(t)
	sid := "s-checked"
	task := h.hold(sid, 0)
	h.edit(sid, "checked.py", "x = 1\n", 0)
	stop := func() string { return h.hookAs(sid, "stop", "/hook/wait", nil).(string) }
	if text := stop(); !strings.Contains(text, "Check in now") {
		t.Fatalf("first stop said %q", text)
	}
	if status, answer := h.l.local("pastor_task", M{"action": "checkin", "task": task, "text": "done, awaiting review"}, caller(sid)); status != 200 {
		t.Fatalf("checkin %d %v", status, answer)
	}
	session, err := h.l.d.Caller(caller(sid))
	if err != nil || session == nil {
		t.Fatalf("session %v %v", session, err)
	}
	for i := 0; i < 3; i++ {
		h.l.d.atStop(session, "Stop")
	}
	h.l.d.work.Ask(func() (any, error) { return nil, nil })
	if state := h.task(task)["state"]; state != "working" {
		t.Fatalf("state %v after stops following a check-in", state)
	}
	h.hookAs(sid, "session_start", "/hook/pre-tool", M{"hook_event_name": "PreToolUse", "tool_name": "Write",
		"tool_input": M{"file_path": filepath.Join(h.repo, "checked.py"), "content": "x = 2\n"}})
	h.edit(sid, "checked.py", "x = 2\n", 0)
	if text := stop(); !strings.Contains(text, "Check in now") {
		t.Fatalf("stop after a new edit said %q", text)
	}
}
