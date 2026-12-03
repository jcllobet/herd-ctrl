package daemon

import (
	"errors"
	"fmt"
	"net/url"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/regions"
)

const (
	askTimeout   = 3 * pushTimeout
	troubleMS    = 10 * 60 * 1000
	retryMS      = 60 * 1000
	checkIn      = "You ended your turn while you hold task %[1]s, without checking in. Check in now with pastor_task(action=\"checkin\", task=\"%[1]s\", text=\"<what you did and what is next>\"), or complete it. If you stop again without checking in, Pastor pauses the task with your saved work."
	usageLow     = "Your usage is at %[1]d%% of the %[2]s window and resets at %[3]s. Finish the step you are on, check in on task %[4]s with pastor_task(action=\"checkin\", task=\"%[4]s\", text=\"<what is done and what is next>\"), then pause it with pastor_task(action=\"pause\", task=\"%[4]s\"). Start no new edits: another agent with usage left carries it on from your note."
	usageDenied  = "Usage low: check in and pause task %[1]s with pastor_task(action=\"pause\", task=\"%[1]s\"). Pastor denies new edits until then."
	passingError = "Your last turn on task %[1]s ended on a passing API error (%[2]s). Carry on where you stopped; Pastor pauses the task if this lasts 10 minutes."
	beforeClaim  = "Pastor keeps %[1]s on this laptop for task %[2]s: they held your owner's changes from before the claim, so none of their changes are shared. Say in your check-in note what you changed in them."
	resumedText  = "Your usage is back, and task %[1]s is yours again with a new claim. Read its records with pastor_task(action=\"records\", task=\"%[1]s\") and carry on where you stopped."
	takeText     = "Task %[1]s is yours now: another of your owner's agents paused it, and Pastor moved it to you with a new claim. Read its records with pastor_task(action=\"records\", task=\"%[1]s\"). Pull main, fetch the snapshot ref of the latest record, check that git diff <base> <commit> hashes to its diff_sha256, apply it with git apply -3, then carry on from its note."
)

var (
	windows = map[string]string{"five_hour": "5-hour", "seven_day": "7-day"}
	kinds   = map[string]string{"checkin": "checkin", "complete": "completed", "pause": "paused"}
	writes  = map[string]string{"renew": "renew", "checkin": "records", "complete": "records", "pause": "records"}
)

// Snap is the newest snapshot pushed for a claim.
type Snap struct {
	Ref       string `json:"ref"`
	Commit    string `json:"commit"`
	TakenAtMS int64  `json:"taken_at_ms"`
	Tree      string `json:"tree,omitempty"`
}

// Held is a session's claim on a task, with what the daemon keeps for it: the checkout as it was at the claim,
// the newest snapshot, the lease and slice timers, and the usage-low check-in.
type Held struct {
	Claim     string            `json:"claim"`
	Epoch     int64             `json:"epoch"`
	Root      string            `json:"root"`
	Paused    string            `json:"paused,omitempty"`
	Moved     string            `json:"moved,omitempty"`
	Late      bool              `json:"late,omitempty"`
	ClaimedMS int64             `json:"claimed_ms"`
	RenewMS   int64             `json:"renew_ms"`
	SliceMS   int64             `json:"slice_ms"`
	Checked   bool              `json:"checked,omitempty"`
	Asked     bool              `json:"asked,omitempty"`
	ScanMS    int64             `json:"scan_ms"`
	RetryMS   int64             `json:"retry_ms"`
	BackoffMS int64             `json:"backoff_ms"`
	Since     string            `json:"since,omitempty"`
	Baseline  *Baseline         `json:"-"`
	Snap      *Snap             `json:"snap,omitempty"`
	Shared    map[string]string `json:"shared,omitempty"`
	Bases     map[string]string `json:"bases,omitempty"`
	Told      []string          `json:"told,omitempty"`
	LowMS     int64             `json:"low_ms,omitempty"`
	LowCalls  int               `json:"low_calls,omitempty"`
	LowResets *int64            `json:"low_resets,omitempty"`
	LandedTip string            `json:"landed_tip,omitempty"`
	LandedMS  int64             `json:"landed_ms,omitempty"`
}

type heldTask struct {
	task string
	held *Held
}

type workJob struct {
	run  func() (any, error)
	done chan workResult
}

type workResult struct {
	value any
	err   error
}

// Work runs everything about claims on one goroutine: claims, snapshots, records, renewals, pauses and the
// release of regions once they are on main. Other goroutines hand it jobs and may wait for the answer.
type Work struct {
	d     *Daemon
	jobs  chan workJob
	snaps *Snapshots
	over  chan struct{}
}

func newWork(d *Daemon) *Work {
	return &Work{d: d, jobs: make(chan workJob, 1024), snaps: newSnapshots(d.Home), over: make(chan struct{})}
}

// Submit runs job on the work goroutine later.
func (w *Work) Submit(job func()) {
	w.jobs <- workJob{run: func() (any, error) { job(); return nil, nil }}
}

// Ask runs job on the work goroutine and waits for it, at most 3 minutes. A job must never Ask itself.
func (w *Work) Ask(job func() (any, error)) (any, error) { return w.AskWithin(askTimeout, job) }

// AskWithin is Ask with a caller's own deadline, for a hook that must answer within its harness's limit. The
// job stays queued and still runs, so what it does is done either way; only the waiting stops.
func (w *Work) AskWithin(budget time.Duration, job func() (any, error)) (any, error) {
	done := make(chan workResult, 1)
	w.jobs <- workJob{run: job, done: done}
	select {
	case r := <-done:
		return r.value, r.err
	case <-time.After(budget):
		platform.Log("daemon.work_late", "waited_ms", budget.Milliseconds())
		return nil, platform.Errorf("daemon_busy", "It finishes that call on its own; read the task before trying again.",
			"the daemon's work thread did not answer within %d ms", budget.Milliseconds())
	}
}

func (w *Work) run() {
	defer close(w.over)
	next := time.Now()
	for !w.d.hub.stopped() {
		if !time.Now().Before(next) {
			next = time.Now().Add(w.d.o.Tick)
			w.safely(workJob{run: func() (any, error) { w.Duties(); return nil, nil }})
			continue
		}
		timer := time.NewTimer(time.Until(next))
		select {
		case j := <-w.jobs:
			timer.Stop()
			w.safely(j)
		case <-timer.C:
		case <-w.d.hub.Stop:
			timer.Stop()
			return
		}
	}
}

func (w *Work) safely(j workJob) {
	var r workResult
	func() {
		defer func() {
			if p := recover(); p != nil {
				r.err = fmt.Errorf("the work job failed: %v", p)
			}
		}()
		r.value, r.err = j.run()
	}()
	if j.done != nil {
		j.done <- r
	} else if r.err != nil {
		platform.Log("daemon.work_failed", "error", r.err.Error())
	}
}

func (w *Work) call(s *Session, path string, body any) (int, any, error) {
	return w.d.hub.Answer(s, path, body, 0)
}

func (w *Work) sorted(s *Session, keep func(*Held) bool) []heldTask {
	w.d.state.mu.Lock()
	defer w.d.state.mu.Unlock()
	var out []heldTask
	for task, held := range s.Claims {
		if keep(held) {
			out = append(out, heldTask{task, held})
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].held.ClaimedMS != out[j].held.ClaimedMS {
			return out[i].held.ClaimedMS > out[j].held.ClaimedMS
		}
		return out[i].task < out[j].task
	})
	return out
}

// Held lists the tasks a session holds live, newest claim first.
func (w *Work) Held(s *Session) []heldTask {
	return w.sorted(s, func(h *Held) bool { return h.Paused == "" && h.Moved == "" })
}

func (w *Work) Paused(s *Session) []heldTask {
	return w.sorted(s, func(h *Held) bool { return h.Paused != "" && h.Moved == "" })
}

func (w *Work) Former(s *Session) []string {
	out := []string{}
	for _, t := range w.sorted(s, func(h *Held) bool { return h.Moved != "" }) {
		out = append(out, t.task)
	}
	sort.Strings(out)
	return out
}

func (w *Work) current(s *Session, task string, held *Held) bool {
	w.d.state.mu.Lock()
	defer w.d.state.mu.Unlock()
	return s.Claims[task] == held
}

// update changes a claim under the state's lock and keeps it.
func (w *Work) update(s *Session, task string, held *Held, change func(h *Held)) {
	w.d.state.mu.Lock()
	defer w.d.state.mu.Unlock()
	change(held)
	s.Claims[task] = held
	w.d.state.dirty = true
}

func (w *Work) copyOf(held *Held) Held {
	w.d.state.mu.Lock()
	defer w.d.state.mu.Unlock()
	return *held
}

func (w *Work) Claimed(s *Session, task string, body M) error {
	_, err := w.Ask(func() (any, error) { w.claimed(s, task, body); return nil, nil })
	return err
}

func (w *Work) claimed(s *Session, task string, body M) {
	now := platform.NowMS()
	w.d.state.mu.Lock()
	cwd := s.Cwd
	held := &Held{}
	if old := s.Claims[task]; old != nil {
		*held = *old
		held.Moved = ""
	}
	w.d.state.mu.Unlock()
	root := ""
	if cwd != "" {
		root = w.d.guard.root(cwd)
	}
	if root != "" && held.Baseline == nil {
		since, baseline, err := w.snaps.Baseline(root)
		if err != nil {
			platform.Log("record.baseline_failed", "agent", s.Agent, "task", task, "error", err.Error())
			if toplevel(root) == "" {
				root = ""
			}
		} else {
			held.Since, held.Baseline = since, baseline
		}
	}
	slice, _ := num(body["slice_ends_ms"])
	if slice == 0 {
		slice = now + 900_000
	}
	epoch, _ := num(body["epoch"])
	held.Claim, held.Epoch, held.Root = str(body["claim"]), epoch, root
	held.Paused, held.Late, held.ClaimedMS = "", false, now
	held.RenewMS = now + max(1, leaseLeft(body, now))/3
	held.SliceMS = max(1000, slice-now)
	held.Checked, held.Asked, held.ScanMS, held.RetryMS, held.BackoffMS = false, false, 0, 0, 0
	w.d.state.KeepClaim(s, task, held)
	platform.Log("daemon.task_held", "agent", s.Agent, "task", task)
}

// leaseLeft is how long the hub says this claim's lease still has; none, or one already past, is no time at all.
func leaseLeft(body M, now int64) int64 {
	lease, _ := num(body["lease_until_ms"])
	return max(0, lease-now)
}

func (w *Work) due(s *Session, h Held, now int64) bool {
	if h.RetryMS != 0 {
		return now >= h.RetryMS
	}
	pushed := int64(0)
	if h.Snap != nil {
		pushed = h.Snap.TakenAtMS
	}
	w.d.state.mu.Lock()
	toolMS := s.ToolMS
	w.d.state.mu.Unlock()
	quiet, snapshot := now-h.ScanMS, w.d.o.Snapshot.Milliseconds()
	return quiet >= snapshot || toolMS > h.ScanMS && quiet >= w.d.o.Rescan.Milliseconds() && now-pushed >= snapshot
}

func (w *Work) later(s *Session, task string, held *Held, why string) {
	var backoff int64
	w.update(s, task, held, func(h *Held) {
		h.BackoffMS = min(max(2*h.BackoffMS, w.d.o.Retry.Milliseconds()), w.d.o.Snapshot.Milliseconds())
		h.RetryMS = platform.NowMS() + h.BackoffMS
		backoff = h.BackoffMS
	})
	platform.Log("record.push_later", "agent", s.Agent, "task", task, "why", why, "retry_in_ms", backoff)
}

func (w *Work) save(s *Session, task string, h Held, shared map[string]string) *Saved {
	if h.Baseline == nil {
		err := errors.New("the checkout was not read when the task was claimed")
		platform.Log("record.snapshot_failed", "agent", s.Agent, "task", task, "error", err.Error())
		return w.snaps.Last(h.Root, h.Snap, err.Error())
	}
	saved, err := w.snaps.Save(h.Root, task, h.Baseline, h.Since, shared)
	if err != nil {
		platform.Log("record.snapshot_failed", "agent", s.Agent, "task", task, "error", err.Error())
		return w.snaps.Last(h.Root, h.Snap, err.Error())
	}
	return saved
}

// share takes a snapshot of the task's work and pushes it to refs/pastor/work/<task> on the origin, once the
// hub confirms the claim still holds. It returns nil when the claim was lost.
func (w *Work) share(s *Session, task string, held *Held) *Saved {
	w.update(s, task, held, func(h *Held) { h.ScanMS = platform.NowMS() })
	h := w.copyOf(held)
	saved := w.save(s, task, h, nil)
	w.tellBefore(s, task, held, saved)
	if saved.Failed != "" {
		w.later(s, task, held, saved.Failed)
		return saved
	}
	if saved.Commit == "" || h.Snap != nil && saved.Tree == h.Snap.Tree {
		w.update(s, task, held, func(h *Held) { h.RetryMS = 0 })
		return saved
	}
	status, body, err := w.call(s, "/v1/tasks/"+task+"/snapshot", M{"claim": h.Claim})
	if err != nil {
		w.later(s, task, held, "the hub cannot confirm the claim")
		return saved
	}
	if status != 200 {
		if errorCode(body) == "claim_lost" {
			w.lost(s, task, held)
			return nil
		}
		w.later(s, task, held, fmt.Sprintf("the claim check answered %d", status))
		return saved
	}
	landed := w.snaps.Push(h.Root, task, saved.Commit)
	if landed == "" {
		w.later(s, task, held, "the origin refused or cannot be reached")
		return saved
	}
	// The hub's task_snapshot@1 takes the ref, the commit and the time and nothing else; the tree is the
	// daemon's own, for telling the next snapshot apart from this one.
	snap := &Snap{Ref: landed, Commit: saved.Commit, TakenAtMS: saved.TakenAtMS}
	w.update(s, task, held, func(h *Held) {
		h.Snap = &Snap{Ref: landed, Commit: saved.Commit, TakenAtMS: saved.TakenAtMS, Tree: saved.Tree}
		h.Shared, h.RetryMS, h.BackoffMS = saved.Prints, 0, 0
	})
	platform.Log("record.snapshot", "agent", s.Agent, "task", task, "commit", saved.Commit, "landed", landed,
		"files", len(saved.Files), "withheld", len(saved.Withheld))
	if status, _, err := w.call(s, "/v1/tasks/"+task+"/snapshot", M{"claim": h.Claim, "snapshot": snap}); err != nil || status != 200 {
		platform.Log("record.snapshot_unreported", "agent", s.Agent, "task", task, "status", status)
	}
	return saved
}

func (w *Work) tellBefore(s *Session, task string, held *Held, saved *Saved) {
	var fresh []string
	w.update(s, task, held, func(h *Held) {
		for _, wh := range saved.Withheld {
			if wh.Why == "before_claim" && !slices.Contains(h.Told, wh.Path) {
				fresh = append(fresh, wh.Path)
			}
		}
		h.Told = append(slices.Clone(h.Told), fresh...)
	})
	if len(fresh) > 0 {
		shown := fresh[:min(5, len(fresh))]
		w.d.state.Tell(s, fmt.Sprintf("bc_%s_%d", task, platform.NowMS()), task,
			fmt.Sprintf(beforeClaim, strings.Join(shown, ", "), task), 0, "", "")
		platform.Log("record.before_claim", "agent", s.Agent, "task", task, "files", fresh)
	}
}

// record builds a work record of the task's work now: a fresh snapshot (pushed), or for late work one that is
// never pushed and holds only what changed since the last one that was.
func (w *Work) record(s *Session, task string, held *Held, kind, note, reason string, resetsAtMS *int64) (M, error) {
	h := w.copyOf(held)
	if h.Root == "" {
		where := s.Cwd
		if where == "" {
			where = "this session"
		}
		return nil, platform.Errorf("invalid_state", "Pastor builds records only from a git repository. Pass your own record instead.",
			"%s is not a git repository with a commit", where)
	}
	status, view, err := w.call(s, "/v1/tasks/"+task, nil)
	if err != nil {
		return nil, err
	}
	if status != 200 {
		return nil, platform.Errorf("not_found", "Try again shortly.", "task %s cannot be read now (%d)", task, status)
	}
	var saved *Saved
	snap := h.Snap
	if kind == "late_work" {
		shared := h.Shared
		if shared == nil {
			shared = map[string]string{}
		}
		saved = w.save(s, task, h, shared)
		if saved.Failed != "" {
			saved.Files, saved.Diff, saved.Withheld = nil, "", nil
		}
		snap = nil
	} else {
		if saved = w.share(s, task, held); saved == nil {
			return nil, platform.Errorf("claim_lost", "Read the task with pastor_task(action=\"show\") before writing to it again.",
				"%s holds no live claim on task %s", s.Agent, task)
		}
		snap = w.copyOf(held).Snap
	}
	seq, _ := num(obj(view)["record_seq"])
	return workRecord(saved, recordFields{Task: task, Repo: str(obj(view)["space"]), Seq: seq + 1, Kind: kind,
		Agent: s.Agent, Harness: s.Harness, Note: note, Snap: snap, Reason: reason, ResetsAtMS: resetsAtMS})
}

// Write is pastor_task's renew, checkin, complete and pause, run on the work goroutine.
func (w *Work) Write(s *Session, task, action string, args M, shareable func(any) (any, error)) (int, any, error) {
	type answer struct {
		status int
		body   any
	}
	got, err := w.Ask(func() (any, error) {
		status, body, err := w.write(s, task, action, args, shareable)
		return answer{status, body}, err
	})
	if err != nil {
		return 0, nil, err
	}
	a := got.(answer)
	return a.status, a.body, nil
}

func (w *Work) write(s *Session, task, action string, args M, shareable func(any) (any, error)) (int, any, error) {
	w.d.state.mu.Lock()
	held := s.Claims[task]
	w.d.state.mu.Unlock()
	if held == nil || held.Moved != "" {
		why := fmt.Sprintf("%s holds no claim on task %s", s.Agent, task)
		if held != nil {
			why = held.Moved
		}
		return 0, nil, platform.Errorf("claim_lost", "Claim it first with pastor_task(action=\"claim\", task=...).", "%s", why)
	}
	if action == "complete" {
		if err := w.onMainFirst(s, task, held); err != nil {
			return 0, nil, err
		}
	}
	h := w.copyOf(held)
	body := M{"claim": h.Claim}
	if record, given := args["record"]; action != "renew" && given {
		shown, err := shareable(record)
		if err != nil {
			return 0, nil, err
		}
		body["record"] = shown
	} else if kind, ok := kinds[action]; ok {
		reason, resets := "", (*int64)(nil)
		if action == "pause" {
			reason = "stopped"
			if h.LowMS != 0 {
				reason, resets = "usage_low", h.LowResets
			}
		}
		record, err := w.record(s, task, held, kind, str(args["text"]), reason, resets)
		if err != nil {
			return 0, nil, err
		}
		body["record"] = record
	}
	if text := str(args["text"]); action == "complete" && text != "" {
		body["result"] = text
	}
	status, answer, err := w.call(s, "/v1/tasks/"+task+"/"+writes[action], body)
	if err != nil {
		return 0, nil, err
	}
	state := ""
	if status == 200 {
		state = str(obj(obj(answer)["task"])["state"])
	}
	switch {
	case state == "completed" || errorCode(answer) == "claim_lost":
		w.d.state.KeepClaim(s, task, nil)
	case state == "paused":
		w.update(s, task, held, func(h *Held) { h.Paused = "stopped" })
	case state == "working" && action == "checkin":
		w.update(s, task, held, func(h *Held) { h.Checked, h.Asked = true, false })
	}
	return status, answer, nil
}

func (w *Work) pause(s *Session, task, reason string, resetsAtMS *int64) {
	w.d.state.mu.Lock()
	held := s.Claims[task]
	skip := held == nil || held.Paused != "" || held.Moved != ""
	w.d.state.mu.Unlock()
	if skip {
		return
	}
	platform.Log("pause.snapshot", "agent", s.Agent, "task", task)
	record, err := w.record(s, task, held, "paused", "Paused by the daemon: "+reason+".", reason, resetsAtMS)
	if err != nil {
		platform.Log("daemon.pause_unsent", "agent", s.Agent, "task", task, "reason", reason, "error", err.Error())
		return
	}
	status, body, err := w.call(s, "/v1/tasks/"+task+"/records", M{"claim": w.copyOf(held).Claim, "record": record})
	switch {
	case err != nil:
		platform.Log("daemon.pause_unsent", "agent", s.Agent, "task", task, "reason", reason)
	case status == 200:
		w.update(s, task, held, func(h *Held) { h.Paused = reason })
		platform.Log("pause.record", "agent", s.Agent, "task", task, "reason", reason, "resets_at_ms", resetsAtMS)
	case errorCode(body) == "claim_lost":
		w.lost(s, task, held)
	default:
		platform.Log("daemon.pause_refused", "agent", s.Agent, "task", task, "status", status, "error", errorCode(body))
	}
}

func (w *Work) Pause(s *Session, task, reason string, resetsAtMS *int64) {
	w.Submit(func() { w.pause(s, task, reason, resetsAtMS) })
}

// Resumed takes a paused task back for its own session. The error is the work goroutine not answering within
// the caller's budget, which is not the task refusing: the job it queued still runs.
func (w *Work) Resumed(s *Session, task string, budget time.Duration) (bool, error) {
	got, err := w.AskWithin(budget, func() (any, error) { return w.resumed(s, task), nil })
	if err != nil {
		return false, err
	}
	return got.(bool), nil
}

func (w *Work) resumed(s *Session, task string) bool {
	platform.Log("resume.check", "agent", s.Agent, "task", task)
	status, body, err := w.call(s, "/v1/tasks/"+task+"/resume", M{})
	if err == nil && status == 200 && str(obj(body)["claim"]) != "" {
		w.claimed(s, task, obj(body))
		w.d.state.mu.Lock()
		limited := s.Limited
		s.Limited = false
		w.d.state.mu.Unlock()
		if limited {
			w.d.hub.Later(s, usagePath(s), M{"state": "ok", "source": "resumed"}, false)
		}
		return true
	}
	platform.Log("daemon.resume_refused", "agent", s.Agent, "task", task, "status", status)
	return false
}

// Took claims a handoff offered to this session and holds its task, within the caller's budget as Resumed does.
func (w *Work) Took(s *Session, handoff, task string, budget time.Duration) (bool, error) {
	status, body, err := w.d.hub.Answer(s, "/v1/handoffs/"+handoff+"/claim", M{}, budget)
	if err == nil && status == 200 && str(obj(body)["claim"]) != "" {
		if _, err := w.AskWithin(budget, func() (any, error) { w.claimed(s, task, obj(body)); return nil, nil }); err != nil {
			return false, err
		}
		platform.Log("handoff.taken", "agent", s.Agent, "task", task, "handoff", handoff)
		return true, nil
	}
	if errors.Is(err, errHubUnreachable) {
		return false, err
	}
	platform.Log("handoff.refused", "agent", s.Agent, "task", task, "handoff", handoff, "status", status)
	return false, nil
}

// lost handles a claim the hub no longer honours: a pause of this session's own it takes back when it can, edits
// since the last snapshot are posted as late work (never pushed), and the claim is kept as moved, paused or gone.
func (w *Work) lost(s *Session, task string, held *Held) {
	status, payload, err := w.call(s, "/v1/tasks/"+task, nil)
	if err != nil {
		platform.Log("daemon.claim_unchecked", "agent", s.Agent, "task", task, "error", err.Error())
		return
	}
	view := obj(payload)
	ok := status == 200 && view != nil
	mine := ok && (view["state"] == "paused" || view["state"] == "offered") && str(obj(view["paused"])["by"]) == s.Agent
	if mine && w.d.state.Alive(s) && w.resumed(s, task) {
		return
	}
	h := w.copyOf(held)
	if ok && h.Root != "" && !h.Late {
		w.lateWork(s, task, held, h)
	}
	why := ""
	if ok {
		why = moved(task, s.Agent, view)
	}
	switch {
	case why != "":
		w.d.state.KeepClaim(s, task, &Held{Moved: why, Claim: h.Claim})
	case mine:
		reason := str(obj(view["paused"])["reason"])
		if reason == "" {
			reason = "paused"
		}
		copied := h
		copied.Late, copied.Paused = true, reason
		w.d.state.KeepClaim(s, task, &copied)
	default:
		w.d.state.KeepClaim(s, task, nil)
	}
	platform.Log("daemon.claim_lost", "agent", s.Agent, "task", task, "state", view["state"], "moved", why)
}

func (w *Work) lateWork(s *Session, task string, held *Held, h Held) {
	record, err := w.record(s, task, held, "late_work", "Late work: edited after the last snapshot, never pushed.", "", nil)
	if err != nil {
		platform.Log("daemon.late_work_failed", "agent", s.Agent, "task", task, "error", err.Error())
		return
	}
	if len(list(record["files"])) == 0 && len(list(record["withheld"])) == 0 {
		return
	}
	status, _, err := w.call(s, "/v1/tasks/"+task+"/records", M{"claim": h.Claim, "record": record})
	if err != nil {
		platform.Log("daemon.late_work_failed", "agent", s.Agent, "task", task, "error", err.Error())
		return
	}
	var files []string
	for _, f := range list(record["files"]) {
		files = append(files, str(obj(f)["path"]))
	}
	platform.Log("record.late_work", "agent", s.Agent, "task", task, "status", status, "files", files)
}

func moved(task, agent string, view M) string {
	who := str(view["controller"])
	if who == "" {
		who = str(obj(view["paused"])["by"])
	}
	if who != "" && who != agent {
		return fmt.Sprintf("task %s moved to %s", task, who)
	}
	if view["state"] == "ready" {
		return fmt.Sprintf("task %s is ready for anyone to claim again", task)
	}
	return ""
}

func (w *Work) renew(s *Session, task string, held *Held, alive bool) {
	claim := w.copyOf(held).Claim
	path := "/v1/tasks/" + task + "/snapshot"
	if alive {
		path = "/v1/tasks/" + task + "/renew"
	}
	status, body, err := w.call(s, path, M{"claim": claim})
	if err != nil {
		return
	}
	now := platform.NowMS()
	if status == 200 && obj(body) != nil {
		// While it holds the task it asks again a third of the way into the lease, but never more than once a
		// second, however short a lease the hub answered with.
		w.update(s, task, held, func(h *Held) { h.RenewMS = now + max(1000, leaseLeft(obj(body), now)/3) })
		event := "task.checked"
		if alive {
			event = "task.renewed"
		}
		platform.Log(event, "agent", s.Agent, "task", task)
	} else if errorCode(body) == "claim_lost" {
		w.lost(s, task, held)
	}
}

// Duties is the work goroutine's tick: renew each lease, snapshot, release regions that landed on main, and pause
// a task whose session has been busy without a tool call for two slices.
func (w *Work) Duties() {
	now := platform.NowMS()
	for _, s := range w.d.state.withClaims() {
		alive := w.d.state.Alive(s)
		for _, t := range w.Held(s) {
			w.safeDuty(s, t.task, func() { w.duty(s, t.task, t.held, alive, now) })
		}
		// Landing is a fact about the checkout, not about the session: a task this session paused keeps its
		// regions parked until their change is on origin/main, and this daemon is what watches for it.
		for _, t := range w.Paused(s) {
			if w.copyOf(t.held).Root != "" {
				w.safeDuty(s, t.task, func() { w.land(s, t.task, t.held, "parked") })
			}
		}
	}
}

func (w *Work) safeDuty(s *Session, task string, run func()) {
	defer func() {
		if p := recover(); p != nil {
			platform.Log("daemon.duty_failed", "agent", s.Agent, "task", task, "error", fmt.Sprint(p))
		}
	}()
	run()
}

func (w *Work) duty(s *Session, task string, held *Held, alive bool, now int64) {
	if now >= w.copyOf(held).RenewMS {
		w.renew(s, task, held, alive)
	}
	if !w.current(s, task, held) {
		return
	}
	if h := w.copyOf(held); h.Root != "" && w.due(s, h, now) {
		w.share(s, task, held)
	}
	if w.current(s, task, held) && w.copyOf(held).Root != "" {
		w.land(s, task, held, "held")
	}
	w.d.state.mu.Lock()
	busy, toolMS := s.Activity == "busy", s.ToolMS
	w.d.state.mu.Unlock()
	h := w.copyOf(held)
	if w.current(s, task, held) && alive && busy && now-max(toolMS, h.ClaimedMS) >= 2*h.SliceMS {
		w.pause(s, task, "stalled", nil)
	}
}

type intent struct{ file, region string }

func (w *Work) intents(s *Session, task, state string) ([]intent, error) {
	status, body, err := w.call(s, "/v1/intents?task="+url.QueryEscape(task), nil)
	if err != nil {
		return nil, err
	}
	if status != 200 || obj(body) == nil {
		return nil, platform.Errorf("invalid_state", "Try again shortly.", "the hub did not list the intents of task %s (%d)", task, status)
	}
	var out []intent
	for _, i := range list(obj(body)["intents"]) {
		m := obj(i)
		if m["state"] == state && m["task"] == task {
			out = append(out, intent{str(m["file"]), str(m["region"])})
		}
	}
	return out, nil
}

func (w *Work) unlanded(root, ref string, held []intent) map[intent]bool {
	found := map[string][]string{}
	out := map[intent]bool{}
	for _, i := range held {
		if _, ok := found[i.file]; !ok {
			found[i.file] = guard.Pending(root, ref, i.file)
		}
		for _, p := range found[i.file] {
			if regions.Overlaps(p, i.region) {
				out[i] = true
			}
		}
	}
	return out
}

// onMainFirst refuses to complete a task while a region it holds has changes that are not on origin/main.
func (w *Work) onMainFirst(s *Session, task string, held *Held) error {
	root := w.copyOf(held).Root
	if root == "" {
		return nil
	}
	ref, _ := guard.Main(root)
	if ref == "" {
		return nil
	}
	mine, err := w.intents(s, task, "held")
	if err != nil {
		return err
	}
	waiting := w.unlanded(root, ref, mine)
	var names []string
	for _, i := range mine {
		if waiting[i] && len(names) < 5 {
			names = append(names, regions.Label(i.file, i.region))
		}
	}
	if len(names) > 0 {
		return platform.Errorf("invalid_state", "Commit and push them to main first; Pastor releases each region once its change is on origin/main. Then complete the task.",
			"%s of task %s has changes that are not on origin/main", strings.Join(names, ", "), task)
	}
	return nil
}

// land releases each region of the task in state whose change reached origin/main since it was first edited,
// naming the commit that landed it. A parked region is released without a claim, which the pause ended.
func (w *Work) land(s *Session, task string, held *Held, state string) {
	h := w.copyOf(held)
	root := h.Root
	ref, tip := guard.Main(root)
	w.d.state.mu.Lock()
	toolMS := s.ToolMS
	w.d.state.mu.Unlock()
	if tip == "" || h.LandedTip == tip && h.LandedMS == toolMS {
		return
	}
	mine, err := w.intents(s, task, state)
	if err != nil {
		return
	}
	waiting := w.unlanded(root, ref, mine)
	head := guard.Resolve(root, "HEAD")
	bases := map[string]string{}
	for k, v := range h.Bases {
		bases[k] = v
	}
	seen := map[[2]string][]string{}
	landed := map[string][]any{}
	var order []string
	for _, i := range mine {
		label := regions.Label(i.file, i.region)
		if _, ok := bases[label]; !ok {
			bases[label] = head
		}
		base := bases[label]
		if waiting[i] || base == head {
			continue
		}
		listed, _ := guard.Git(root, "rev-list", "--max-count=50", base+".."+ref, "--", i.file)
		for _, commit := range strings.Fields(listed) {
			key := [2]string{commit, i.file}
			if _, ok := seen[key]; !ok {
				seen[key] = guard.ChangedIn(root, commit, i.file)
			}
			if overlapsAny(seen[key], i.region) {
				if landed[commit] == nil {
					order = append(order, commit)
				}
				landed[commit] = append(landed[commit], M{"file": i.file, "region": i.region})
				break
			}
		}
	}
	for _, commit := range order {
		body := M{"task": task, "commit": commit, "intents": landed[commit]}
		if state == "held" {
			body["claim"] = h.Claim
		}
		status, _, _ := w.call(s, "/v1/intents/release", body)
		event := "intent.release_refused"
		if status == 200 {
			event = "intent.released"
		}
		platform.Log(event, "agent", s.Agent, "task", task, "commit", commit, "status", status)
	}
	w.update(s, task, held, func(h *Held) { h.Bases, h.LandedTip, h.LandedMS = bases, tip, toolMS })
}

func overlapsAny(found []string, region string) bool {
	for _, r := range found {
		if regions.Overlaps(r, region) {
			return true
		}
	}
	return false
}

// AtStop is a turn's end: a task past its usage line pauses; one checked in since its last edit is fine; one
// edited since is asked to check in once, and paused the next time.
func (w *Work) AtStop(s *Session) {
	w.Submit(func() { w.atStop(s) })
}

func (w *Work) atStop(s *Session) {
	for _, t := range w.Held(s) {
		h := w.copyOf(t.held)
		switch {
		case h.LowMS != 0:
			w.update(s, t.task, t.held, func(h *Held) { h.ScanMS = 0 })
			w.pause(s, t.task, "usage_low", h.LowResets)
		case h.Checked:
			w.update(s, t.task, t.held, func(h *Held) { h.ScanMS, h.Asked = 0, false })
		case !h.Asked:
			w.update(s, t.task, t.held, func(h *Held) { h.ScanMS, h.Asked = 0, true })
			w.d.state.Tell(s, fmt.Sprintf("ck_%s_%d", t.task, platform.NowMS()), t.task, fmt.Sprintf(checkIn, t.task), 0, "", "")
			platform.Log("pause.checkin_asked", "agent", s.Agent, "task", t.task)
		default:
			w.update(s, t.task, t.held, func(h *Held) { h.ScanMS = 0 })
			w.pause(s, t.task, "stopped", nil)
		}
	}
}

func (w *Work) AtEnd(s *Session) {
	for _, t := range w.Held(s) {
		w.Pause(s, t.task, "session_closed", nil)
	}
}

func (w *Work) Limited(s *Session, reason string, resetsAtMS *int64) {
	for _, t := range w.Held(s) {
		w.Pause(s, t.task, reason, resetsAtMS)
	}
}

func clock(ms *int64) string {
	if ms == nil || *ms == 0 {
		return "an unknown time"
	}
	return time.UnixMilli(*ms).UTC().Format("15:04 UTC")
}

// Usage reports the session's usage to the hub when it changes, and past the line (90% of a window with more
// than 15 minutes to its reset) tells the agent once, per held task, to check in and pause.
func (w *Work) Usage(s *Session, used *adapters.Signal) {
	now := platform.NowMS()
	utilization := 0.0
	if used.Utilization != nil {
		utilization = *used.Utilization
	}
	low := used.Utilization != nil && utilization >= w.d.o.UsageLine && used.ResetsAtMS != nil &&
		*used.ResetsAtMS-now > w.d.o.SameAgent.Milliseconds()
	state := "ok"
	if low {
		state = "low"
	}
	seen := fmt.Sprintf("%s|%.2f|%s", state, utilization, used.Window)
	w.d.state.mu.Lock()
	report := s.UsageSeen != seen
	s.UsageSeen = seen
	w.d.state.mu.Unlock()
	if report {
		body := M{"state": state, "utilization": used.Utilization, "window": nullString(used.Window), "resets_at_ms": nil,
			"source": used.Source}
		if low {
			body["resets_at_ms"] = used.ResetsAtMS
		}
		w.d.hub.Later(s, usagePath(s), body, false)
	}
	if !low {
		return
	}
	w.d.state.mu.Lock()
	calls := s.Calls
	w.d.state.mu.Unlock()
	for _, t := range w.Held(s) {
		if w.copyOf(t.held).LowMS != 0 {
			continue
		}
		w.update(s, t.task, t.held, func(h *Held) { h.LowMS, h.LowCalls, h.LowResets = now, calls, used.ResetsAtMS })
		window := windows[used.Window]
		if window == "" {
			window = used.Window
		}
		if window == "" {
			window = "usage"
		}
		w.d.state.Tell(s, fmt.Sprintf("ul_%s_%d", t.task, now), t.task,
			fmt.Sprintf(usageLow, int(utilization*100+0.5), window, clock(used.ResetsAtMS), t.task), 0, "", "")
		platform.Log("pause.usage_low", "agent", s.Agent, "task", t.task, "utilization", utilization, "source", used.Source)
	}
}

// PastGrace is the refusal for an edit once a usage-low task had its 5 minutes or 10 tool calls.
func (w *Work) PastGrace(s *Session) string {
	w.d.state.mu.Lock()
	calls := s.Calls
	w.d.state.mu.Unlock()
	for _, t := range w.Held(s) {
		h := w.copyOf(t.held)
		if h.LowMS != 0 && (platform.NowMS()-h.LowMS >= w.d.o.Grace.Milliseconds() ||
			calls-h.LowCalls > w.d.o.GraceTools) {
			return fmt.Sprintf(usageDenied, t.task)
		}
	}
	return ""
}

// Trouble is a turn that ended on a passing API error: the agent is told to carry on, and after 10 minutes of
// them its tasks pause.
func (w *Work) Trouble(s *Session, failure string) {
	now := platform.NowMS()
	w.d.state.mu.Lock()
	if s.TroubleMS == 0 {
		s.TroubleMS = now
	}
	since := s.TroubleMS
	w.d.state.mu.Unlock()
	for _, t := range w.Held(s) {
		if now-since >= troubleMS {
			w.Pause(s, t.task, "rate_limit", nil)
		} else {
			w.d.state.Tell(s, fmt.Sprintf("rt_%s_%d", t.task, now), t.task, fmt.Sprintf(passingError, t.task, failure),
				now+retryMS, "", "")
		}
	}
}

func usagePath(s *Session) string {
	return "/v1/agents/" + url.PathEscape(s.Agent) + "/usage"
}
