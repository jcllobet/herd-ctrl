package daemon

import (
	"context"
	"errors"
	"fmt"
	"os/exec"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	replayMS      = 10 * 60 * 1000
	remembered    = 512
	unreadPreview = 200
	pidMax        = 1<<31 - 1
	parentsMS     = 60_000
	parentsKept   = 1024
)

// Options are the daemon's settings beyond its owner, token, hub and home: every interval its loops run on and
// every limit its hooks answer by. A zero field takes the default below, which is the owner's own setting where
// there is one, so nothing reads the environment twice or once per hook.
type Options struct {
	LingerS    float64       // how long a Codex turn's Stop hook waits for a message
	WaitS      float64       // how long a Claude rewake waits for one
	Space      string        // the space every session of this daemon is in, instead of each project's remote
	Heartbeat  time.Duration // how often the hub hears that a session is still there
	Tick       time.Duration // one pass of the work goroutine over the tasks its sessions hold
	Flush      time.Duration // how often a changed state is written
	Stall      time.Duration // how long the state may stay locked before the watchdog ends the process
	Snapshot   time.Duration // quiet time before a held task's work is snapshotted and pushed
	Rescan     time.Duration // quiet time after an edit before the work is looked at again
	Retry      time.Duration // the first backoff after a snapshot or push failed
	Fork       time.Duration // how long a read-only fork has to answer a question
	Intent     time.Duration // how long the edit hook waits for the hub
	UsageLine  float64       // the share of a usage window that counts as low
	SameAgent  time.Duration // a reset nearer than this waits for the agent's own usage
	Grace      time.Duration // how long a usage-low session may still edit
	GraceTools int           // how many more tool calls it may make
}

func (o *Options) defaults() (err error) {
	for _, f := range []struct {
		at  *time.Duration
		was time.Duration
	}{{&o.Heartbeat, 20 * time.Second}, {&o.Tick, 2 * time.Second}, {&o.Flush, 200 * time.Millisecond},
		{&o.Stall, 2 * time.Second}, {&o.Snapshot, 30 * time.Second}, {&o.Rescan, 5 * time.Second},
		{&o.Retry, 5 * time.Second}} {
		if *f.at == 0 {
			*f.at = f.was
		}
	}
	if o.LingerS == 0 {
		o.LingerS = client.LingerS
	}
	if o.WaitS == 0 {
		o.WaitS = client.WaitS
	}
	if o.Fork == 0 {
		o.Fork = time.Duration(platform.Seconds("PASTOR_FORK_TIMEOUT_S", 90)) * time.Millisecond
	}
	if o.UsageLine == 0 {
		o.UsageLine = platform.Number("PASTOR_USAGE_LINE", 0.9)
	}
	if o.SameAgent == 0 {
		o.SameAgent = time.Duration(platform.Seconds("PASTOR_SAME_AGENT_S", 900)) * time.Millisecond
	}
	if o.Grace == 0 {
		o.Grace = time.Duration(platform.Seconds("PASTOR_USAGE_GRACE_S", 300)) * time.Millisecond
	}
	if o.GraceTools == 0 {
		o.GraceTools = platform.Count("PASTOR_USAGE_GRACE_TOOLS", 10)
	}
	if o.Intent == 0 {
		o.Intent, err = hookSeconds()
	}
	return err
}

type Daemon struct {
	Owner, Home string
	o           Options
	state       *State
	hub         *Hub
	guard       *Guard
	negotiator  *Negotiator
	work        *Work
	asked       *Asked
	takeovers   *Takeovers
	parents     parents
	resumeMu    sync.Mutex
	resuming    map[string]bool
	startedMS   int64
	fresh       bool
	started     bool
	sentMu      sync.Mutex
	sent        map[string]M
	sentOrder   []string
	closeOnce   sync.Once
}

func New(owner, ownerToken, hubURL, home string, o Options) (*Daemon, error) {
	if err := o.defaults(); err != nil {
		return nil, err
	}
	st, err := newState(owner, home)
	if err != nil {
		return nil, err
	}
	d := &Daemon{Owner: owner, Home: home, o: o, state: st, resuming: map[string]bool{},
		parents: parents{seen: map[int]parentAt{}}, startedMS: platform.NowMS(), sent: map[string]M{}}
	d.fresh = st.Cursor() == ""
	d.hub = newHub(hubURL, ownerToken, st, o.Space)
	d.guard = newGuard(d)
	d.negotiator = newNegotiator(d)
	d.work = newWork(d)
	d.asked = newAsked(d)
	d.takeovers = newTakeovers(d)
	return d, nil
}

// SetNegotiator plugs in what answers a decision for a party session; without one, decisions are not answered.
func (d *Daemon) SetNegotiator(next nextAct) { d.negotiator.next = next }

func (d *Daemon) Start() {
	d.started = true
	for _, s := range d.state.announce() {
		d.signal(s, "session_start")
	}
	go d.hub.runQueue()
	go d.hub.stream(d.OnEvent)
	go d.negotiator.run()
	go d.flush()
	go d.work.run()
	go d.heartbeat()
	d.takeovers.start()
}

func (d *Daemon) Close() {
	d.closeOnce.Do(func() {
		d.hub.stop()
		d.hub.poke()
		// The work goroutine is the one that still changes state, so the last flush waits for it to end.
		if d.started {
			select {
			case <-d.work.over:
			case <-time.After(d.o.Stall):
				platform.Log("daemon.closing", "state", "the work thread is still busy")
			}
		}
		d.state.Flush()
	})
}

func (d *Daemon) flush() {
	ticker := time.NewTicker(d.o.Flush)
	defer ticker.Stop()
	for {
		select {
		case <-d.hub.Stop:
			return
		case <-ticker.C:
			if err := d.state.Flush(); err != nil {
				platform.Log("daemon.flush_failed", "error", err.Error())
			}
		}
	}
}

func (d *Daemon) heartbeat() {
	for {
		timer := time.NewTimer(d.o.Heartbeat)
		select {
		case <-d.hub.Stop:
			timer.Stop()
			return
		case <-timer.C:
		}
		for _, s := range d.state.beating() {
			_, _, err := d.hub.CallAs(s, "/v1/agents/signal", M{"signal": "heartbeat"}, 0)
			var refused *Refused
			if errors.As(err, &refused) {
				platform.Log("daemon.heartbeat_refused", "agent", s.Agent, "status", refused.Status)
			} else if err != nil {
				platform.Log("daemon.heartbeat_failed", "error", err.Error())
				break
			}
		}
	}
}

func (d *Daemon) signal(s *Session, names ...string) {
	for _, name := range names {
		d.hub.Later(s, "/v1/agents/signal", M{"signal": name}, false)
	}
}

func (d *Daemon) settle(s *Session) {
	readOnes, spentOnes := d.state.scan(s)
	for _, e := range readOnes {
		d.hub.Later(s, "/v1/receipts", receiptUpdate(e.ID(), read, ""), false)
	}
	for _, e := range spentOnes {
		platform.Log("daemon.given_up", "agent", s.Agent, "message", e.ID(), "deliveries", e.Deliveries)
	}
}

func (d *Daemon) delivered(s *Session, entries []Entry, via string) {
	attempts := make([]int, len(entries))
	for i, e := range entries {
		if e.Message["local"] != true {
			d.hub.Later(s, "/v1/receipts", receiptUpdate(e.ID(), delivered, via), false)
		}
		attempts[i] = e.Deliveries
	}
	platform.Log("receipt.updated", "agent", s.Agent, "state", delivered, "via", via, "messages", ids(entries), "attempts", attempts)
}

func (d *Daemon) OnEvent(event M) {
	kind := str(event["type"])
	switch {
	case kind == "message.sent":
		d.onMessage(event)
	case kind == "receipt.updated":
		d.onReceipt(event)
	case kind == "thread.opened":
		d.onThread(event)
	case kind == "thread.participant_joined", kind == "thread.participant_left":
		data := obj(event["data"])
		if thread, agent := str(event["thread"]), str(data["agent"]); thread != "" && agent != "" {
			role := ""
			if kind == "thread.participant_joined" {
				if role = str(data["role"]); role == "" {
					role = "party"
				}
			}
			d.state.noteThread(thread, agent, role)
		}
	case kind == "wake.queued":
		d.onWake(event)
	case strings.HasPrefix(kind, "decision."):
		d.state.noteDecision(kind, obj(event["data"]))
		d.negotiator.consider(event)
	}
	if id := str(event["id"]); id != "" {
		d.state.setCursor(id)
	}
}

func (d *Daemon) onMessage(event M) {
	at, _ := num(event["at_ms"])
	if d.fresh && at < d.startedMS-replayMS {
		return
	}
	message := obj(event["data"])
	if err := contract.CheckValue("message@1", message); err != nil {
		platform.Log("daemon.bad_event", "id", event["id"], "error", err.Error())
		return
	}
	d.sentMu.Lock()
	defer d.sentMu.Unlock()
	id := str(message["id"])
	if _, ok := d.sent[id]; !ok {
		d.sentOrder = append(d.sentOrder, id)
	}
	d.sent[id] = message
	for len(d.sentOrder) > remembered {
		delete(d.sent, d.sentOrder[0])
		d.sentOrder = d.sentOrder[1:]
	}
}

func (d *Daemon) onReceipt(event M) {
	receipt := obj(event["data"])
	d.sentMu.Lock()
	message := d.sent[str(receipt["message"])]
	d.sentMu.Unlock()
	if receipt["state"] != "sent" || message == nil {
		return
	}
	recipient := str(receipt["recipient"])
	if !d.state.accept(message, recipient) {
		return
	}
	platform.Log("daemon.received", "message", message["id"], "sender", message["from"], "urgency", message["urgency"])
	woken := d.sessionOf(recipient)
	if woken == nil {
		return
	}
	alive := d.state.Alive(woken)
	if d.state.hasWake(str(message["id"]), recipient) && !alive || alive && message["urgency"] == "interrupt" && d.reachable(woken) {
		d.startResume(woken)
	}
}

// reachable says whether a session is a Codex one with no waiter open, which the daemon reaches through its
// app-server instead: a running turn is steered, an idle thread gets a turn.
func (d *Daemon) reachable(s *Session) bool {
	d.state.mu.Lock()
	defer d.state.mu.Unlock()
	return s.Harness == "codex" && !d.state.waiting(s) && s.Activity != "offline"
}

func (d *Daemon) sessionOf(agent string) *Session {
	d.state.mu.Lock()
	defer d.state.mu.Unlock()
	var best *Session
	for _, s := range d.state.sessions {
		if s.Agent == agent && s.Harness != "" && (best == nil || s.SeenMS > best.SeenMS) {
			best = s
		}
	}
	return best
}

func (d *Daemon) onWake(event M) {
	wake := obj(event["data"])
	agent, reason := str(wake["agent"]), str(wake["reason"])
	if reason == "handoff" {
		if taker := d.takeovers.of(agent); taker != nil {
			d.takeovers.take(taker, wake)
			return
		}
	}
	s := d.sessionOf(agent)
	if s == nil {
		return
	}
	id, task := str(wake["wake"]), str(wake["task"])
	switch reason {
	case "ask":
		d.asked.take(s, wake)
		return
	case "resume":
		d.state.Tell(s, id, task, fmt.Sprintf(resumedText, task), 0, id, "")
	case "handoff":
		d.state.Tell(s, id, task, fmt.Sprintf(takeText, task), 0, id, str(wake["handoff"]))
	default:
		if !d.state.noteWake(str(wake["message"]), s.Agent, id) {
			return
		}
	}
	alive := d.state.Alive(s)
	platform.Log("wake.state", "agent", s.Agent, "wake", id, "alive", alive)
	if !alive || d.reachable(s) {
		d.startResume(s)
	}
}

// listed says whether a project list in PASTOR_HOME (resume.json, answers-off.json, ...) holds cwd or "*".
func (d *Daemon) listed(name, cwd string) bool {
	var projects []any
	d.state.store.Load(name, &projects)
	here := ""
	if cwd != "" {
		here = guard.Realpath(cwd)
	}
	for _, p := range projects {
		project, ok := p.(string)
		if ok && (project == "*" || here == project || strings.HasPrefix(here, strings.TrimRight(project, "/")+"/")) {
			return true
		}
	}
	return false
}

// admit keeps the entries a session may take now: a wake is taken only once its claim wins. budget is what the
// caller has left; a wake the hub or the work goroutine did not answer within it keeps its place in the inbox,
// with the claim remembered, and is handed over at the session's next boundary.
func (d *Daemon) admit(s *Session, entries []Entry, budget time.Duration) []Entry {
	var admitted, lost []Entry
	for _, e := range entries {
		wake := e.Wake
		if wake == "" || e.Claimed {
			admitted = append(admitted, e)
			continue
		}
		_, _, err := d.hub.CallAs(s, "/v1/wakes/"+wake+"/ack", M{}, budget)
		var status int
		var body any
		if err == nil {
			status, body, err = d.hub.CallAs(s, "/v1/wakes/"+wake+"/claim", M{}, budget)
		}
		if err == nil && (status != 200 || body == nil) {
			lost = append(lost, e)
			platform.Log("wake.refused", "agent", s.Agent, "wake", wake, "status", status)
			continue
		}
		if err != nil {
			platform.Log("wake.unclaimed", "agent", s.Agent, "wake", wake, "error", err.Error())
			continue
		}
		e.Claimed = true
		d.state.claimed(e.Key)
		took, err := d.woken(s, e, budget)
		switch {
		case err != nil:
			platform.Log("wake.unclaimed", "agent", s.Agent, "wake", wake, "error", err.Error())
		case !took:
			lost = append(lost, e)
		default:
			admitted = append(admitted, e)
			event := "wake.claimed"
			if str(e.Message["task"]) != "" {
				event = "resume.woken"
			}
			platform.Log(event, "agent", s.Agent, "wake", wake)
		}
	}
	d.state.Drop(lost)
	return admitted
}

func (d *Daemon) woken(s *Session, e Entry, budget time.Duration) (bool, error) {
	if budget == 0 {
		budget = askTimeout
	}
	if handoff := str(e.Message["handoff"]); handoff != "" {
		return d.work.Took(s, handoff, str(e.Message["task"]), budget)
	}
	task := str(e.Message["task"])
	if task == "" {
		return true, nil
	}
	return d.work.Resumed(s, task, budget)
}

func (d *Daemon) startResume(s *Session) {
	d.resumeMu.Lock()
	if d.resuming[s.Key] {
		d.resumeMu.Unlock()
		return
	}
	d.resuming[s.Key] = true
	d.resumeMu.Unlock()
	go func() {
		defer func() {
			d.resumeMu.Lock()
			delete(d.resuming, s.Key)
			d.resumeMu.Unlock()
		}()
		if err := d.resume(s); err != nil {
			platform.Log("wake.resume_failed", "agent", s.Agent, "error", err.Error())
		}
	}()
}

// resume runs a turn of a closed session with what is waiting for it, when its owner allowed that project. A
// Codex session still open in the app-server pastor codex started is reached there instead, with no list to
// allow it: a running turn takes interrupting messages as a steer, an idle thread starts a turn.
func (d *Daemon) resume(s *Session) error {
	if !adapters.Built(s.Harness, "resume") {
		return nil
	}
	d.state.mu.Lock()
	cwd, id := s.Cwd, adapters.Identity{SessionID: s.SessionID, Cwd: s.Cwd, Transcript: s.Transcript}
	busy := s.Activity == "busy"
	d.state.mu.Unlock()
	live := s.Harness == "codex" && codex.Live(codex.Socket(d.Home), id.SessionID)
	if !live && d.state.Alive(s) {
		return nil
	}
	if !live && !d.listed(client.ResumeFile, cwd) {
		platform.Log("wake.resume_refused", "agent", s.Agent, "cwd", cwd, "why", "resume not allowed for this project")
		return nil
	}
	urgencies := []string{"interrupt", "normal"}
	if live && busy {
		urgencies = urgencies[:1]
	}
	if len(d.state.Due(s, urgencies...)) == 0 {
		return nil
	}
	if !live {
		if _, _, err := d.hub.CallAs(s, "/v1/agents/signal", M{"signal": "session_start"}, 0); err != nil {
			return err
		}
	}
	entries := d.admit(s, d.state.Due(s, urgencies...), 0)
	if len(entries) == 0 {
		return nil
	}
	text := d.state.Take(s, entries)
	via, turn, err := d.wakeTurn(s.Harness, id, text)
	if err != nil {
		d.state.GiveBack(entries)
		platform.Log("wake.resume_failed", "agent", s.Agent, "error", err.Error(), "messages", ids(entries))
		return nil
	}
	platform.Log("wake."+via, "agent", s.Agent, "pid", turn.PID, "messages", ids(entries))
	d.delivered(s, entries, via)
	for event := range turn.Events {
		if sig := adapters.Presence(s.Harness, event); sig != nil && (sig.Kind == adapters.Limited || sig.Kind == adapters.Usage) {
			d.usageSignal(s, sig)
		}
	}
	platform.Log("wake.resume_ended", "agent", s.Agent, "pid", turn.PID)
	return nil
}

func (d *Daemon) wakeTurn(harness string, id adapters.Identity, text string) (string, *adapters.Turn, error) {
	if harness == "codex" {
		return codex.Wake(codex.Socket(d.Home), id, text)
	}
	turn, err := adapters.Resume(id, text)
	return "resume", turn, err
}

func (d *Daemon) usageSignal(s *Session, sig *adapters.Signal) {
	switch sig.Kind {
	case adapters.Usage:
		d.work.Usage(s, sig)
		return
	case adapters.Trouble:
		platform.Log("pause.trouble", "agent", s.Agent, "error", sig.Detail)
		detail := sig.Detail
		if detail == "" {
			detail = "unknown"
		}
		d.work.Trouble(s, detail)
		return
	}
	d.state.mu.Lock()
	s.Limited = true
	d.state.mu.Unlock()
	d.hub.Later(s, usagePath(s), M{"state": "limited", "resets_at_ms": sig.ResetsAtMS, "source": sig.Source}, false)
	platform.Log("pause.signal", "agent", s.Agent, "reason", sig.Reason, "resets_at_ms", sig.ResetsAtMS, "source", sig.Source)
	d.work.Limited(s, sig.Reason, sig.ResetsAtMS)
}

func (d *Daemon) atStop(s *Session, event string) {
	if event == "StopFailure" {
		return
	}
	d.state.mu.Lock()
	s.TroubleMS = 0
	limited := s.Limited
	s.Limited = false
	d.state.mu.Unlock()
	if limited {
		d.hub.Later(s, usagePath(s), M{"state": "ok", "source": "turn_ok"}, false)
	}
	d.work.AtStop(s)
}

func (d *Daemon) onThread(event M) {
	thread := obj(event["data"])
	for _, m := range list(thread["participants"]) {
		member := obj(m)
		role := str(member["role"])
		if role == "" {
			role = "party"
		}
		d.state.noteThread(str(thread["id"]), str(member["agent"]), role)
	}
}

// Caller finds the session an MCP server's call comes from: the session it names, else the live session whose
// hooks share the nearest ancestor process with it, else the live session in the same folder seen last.
func (d *Daemon) Caller(info M) (*Session, error) {
	if info["terminal"] == true {
		return d.state.Terminal(str(info["cwd"])), nil
	}
	live := d.state.Live(str(info["harness"]))
	if wanted := str(info["session"]); wanted != "" {
		for _, s := range live {
			if wanted == s.SessionID || wanted == s.Agent {
				return s, nil
			}
		}
	}
	if pid := adapters.Bounded(info["pid"], 2, pidMax, 1); pid != nil {
		if s := d.byAncestry(int(*pid), live); s != nil {
			return s, nil
		}
	}
	if cwd := str(info["cwd"]); cwd != "" {
		here := guard.Realpath(cwd)
		var best *Session
		d.state.mu.Lock()
		for _, s := range live {
			if s.Cwd != "" && related(here, guard.Realpath(s.Cwd)) && (best == nil || s.SeenMS > best.SeenMS) {
				best = s
			}
		}
		d.state.mu.Unlock()
		if best != nil {
			return best, nil
		}
	}
	return nil, platform.Errorf("not_found", "Pastor learns a session from its hooks. Run any tool in the session, then call this again.",
		"no live Pastor session matches this MCP server")
}

func (d *Daemon) byAncestry(pid int, live []*Session) *Session {
	mine := d.parents.ancestry(pid)[1:]
	type scored struct {
		depth int
		seen  int64
		s     *Session
	}
	var found []scored
	for _, s := range live {
		d.state.mu.Lock()
		var hooks []int
		for p := range s.PPIDs {
			hooks = append(hooks, p)
		}
		seenMS := s.SeenMS
		d.state.mu.Unlock()
		theirs := map[int]bool{}
		for _, p := range hooks {
			for _, a := range d.parents.ancestry(p) {
				theirs[a] = true
			}
		}
		for i, p := range mine {
			if theirs[p] {
				found = append(found, scored{i, -seenMS, s})
				break
			}
		}
	}
	if len(found) == 0 {
		return nil
	}
	sort.Slice(found, func(i, j int) bool {
		if found[i].depth != found[j].depth {
			return found[i].depth < found[j].depth
		}
		return found[i].seen < found[j].seen
	})
	return found[0].s
}

// parents remembers which process started which, for a minute. Finding the session an MCP server's call comes
// from walks up to four parents for the caller and for every live session's hooks, each one a ps, and the MCP
// server makes many calls over its life while its place in the process tree stays as it is.
type parents struct {
	mu   sync.Mutex
	seen map[int]parentAt
}

type parentAt struct {
	ppid int
	atMS int64
}

func (p *parents) of(pid int) int {
	now := platform.NowMS()
	p.mu.Lock()
	if e, ok := p.seen[pid]; ok && now-e.atMS < parentsMS {
		p.mu.Unlock()
		return e.ppid
	}
	p.mu.Unlock()
	ppid := parentOf(pid)
	p.mu.Lock()
	if len(p.seen) >= parentsKept {
		p.seen = map[int]parentAt{}
	}
	p.seen[pid] = parentAt{ppid, now}
	p.mu.Unlock()
	return ppid
}

func (p *parents) ancestry(pid int) []int {
	chain := []int{pid}
	for len(chain) <= 4 {
		parent := p.of(chain[len(chain)-1])
		if parent <= 1 {
			break
		}
		chain = append(chain, parent)
	}
	return chain
}

func parentOf(pid int) int {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "ps", "-o", "ppid=", "-p", strconv.Itoa(pid)).Output()
	if err != nil {
		return 0
	}
	n, _ := strconv.Atoi(strings.TrimSpace(string(out)))
	return n
}

func related(one, other string) bool {
	return one == other || strings.HasPrefix(one, strings.TrimRight(other, "/")+"/") ||
		strings.HasPrefix(other, strings.TrimRight(one, "/")+"/")
}

// Status is the daemon at a glance, for pastor status.
func (d *Daemon) Status() M {
	held := map[*Session][]string{}
	d.state.mu.Lock()
	var all []*Session
	for _, s := range d.state.sessions {
		if s.Harness != "" {
			all = append(all, s)
		}
	}
	d.state.mu.Unlock()
	for _, s := range all {
		held[s] = []string{}
		for _, t := range d.work.Held(s) {
			held[s] = append(held[s], t.task)
		}
	}
	d.state.mu.Lock()
	sessions := []M{}
	for _, s := range all {
		sessions = append(sessions, M{"agent": s.Agent, "harness": s.Harness, "presence": s.presence(), "cwd": s.Cwd,
			"space": nullString(s.Space), "waiting": d.state.waiting(s), "unread": len(d.state.unreadFor(s)), "held": held[s]})
	}
	sort.Slice(sessions, func(i, j int) bool { return str(sessions[i]["agent"]) < str(sessions[j]["agent"]) })
	inbox := len(d.state.inbox)
	d.state.mu.Unlock()
	return M{"owner": d.Owner, "hub": d.hub.URL, "hub_connected": d.hub.Connected(), "sessions": sessions,
		"inbox": inbox, "queued": d.hub.Pending(), "parked": d.hub.Parked()}
}

// claimState is what the agent does about a task it took: carry on with it, resume it, or leave it to the
// controller it moved to.
func claimState(h *Held) string {
	switch {
	case h.Moved != "":
		return "moved"
	case h.Paused != "":
		return "paused"
	}
	return "working"
}

// SessionStatus is what pastor_status shows one session.
func (d *Daemon) SessionStatus(s *Session) M {
	d.state.mu.Lock()
	threads := []M{}
	mine := map[string]bool{}
	for t, members := range d.state.threads {
		if role, ok := members[s.Agent]; ok {
			threads = append(threads, M{"thread": t, "role": role})
			mine[t] = true
		}
	}
	decisions := []M{}
	for _, dec := range d.state.decisions {
		phase, _, _ := strings.Cut(str(dec["phase"]), ".")
		if mine[str(dec["thread"])] && openPhases[phase] {
			decisions = append(decisions, dec)
		}
	}
	unread := []M{}
	for _, e := range d.state.unreadFor(s) {
		preview := M{}
		for k, v := range e.Message {
			preview[k] = v
		}
		preview["text"] = platform.Truncate(str(e.Message["text"]), unreadPreview)
		unread = append(unread, M{"id": e.ID(), "from": e.Message["from"], "act": e.Message["act"],
			"thread": e.Message["thread"], "framed": frame(preview, d.Owner, false)})
	}
	tasks := []M{}
	for task, held := range s.Claims {
		tasks = append(tasks, M{"task": task, "state": claimState(held)})
	}
	out := M{"agent": s.Agent, "owner": s.Owner, "space": nullString(s.Space), "presence": s.presence(),
		"hub": "unreachable", "unread": unread, "threads": threads, "decisions": decisions, "tasks": tasks}
	d.state.mu.Unlock()
	if d.hub.Connected() {
		out["hub"] = "connected"
	}
	return out
}
