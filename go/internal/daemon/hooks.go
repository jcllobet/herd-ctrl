package daemon

import (
	"cmp"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	viaBoundary = "tool_boundary_hook"
	viaRewake   = "rewake_waiter"
	viaLinger   = "linger_hook"
)

// Request is one hook call: its query (harness, ppid, session), its JSON body, and the channel that closes when
// its client is gone, so a parked hook waits on an event rather than asking four times a second.
type Request struct {
	Query map[string]string
	Body  M
	Done  <-chan struct{}
}

func (r Request) harness() string {
	if _, ok := adapters.Harnesses[r.Query["harness"]]; ok {
		return r.Query["harness"]
	}
	if _, ok := r.Body["turn_id"]; ok {
		return "codex"
	}
	return "claude-code"
}

func (r Request) ppid() int {
	if p := adapters.Bounded(r.Query["ppid"], 2, pidMax, 1); p != nil {
		return int(*p)
	}
	return 0
}

// Reply is a hook's answer, and the messages it hands the session once the answer is written.
type Reply struct {
	Body    any
	session *Session
	entries []Entry
	via     string
}

// Hook is one /hook/* route: what it answers, and what it answers when it fails, which must be what its
// harness reads as "nothing to do".
type Hook struct {
	Answer  func(d *Daemon, r Request) (Reply, error)
	Nothing any
}

var Hooks = map[string]Hook{
	"POST /hook/pre-tool":   {preTool, M{}},
	"POST /hook/post-tool":  {postTool, M{}},
	"GET /hook/wait":        {wait, ""},
	"POST /hook/wait":       {wait, ""},
	"POST /hook/linger":     {linger, M{}},
	"POST /hook/session":    {session, M{}},
	"POST /hook/pre-push":   {prePush, M{}},
	"POST /hook/statusline": {statusLine, M{}},
}

func (d *Daemon) arrive(r Request, event string) (*Session, error) {
	harness := r.harness()
	s, err := d.state.Session(harness, adapters.Identify(r.Body), r.ppid())
	if err != nil {
		return nil, err
	}
	d.state.mu.Lock()
	takeover := s.Takeover != ""
	d.state.mu.Unlock()
	if event == adapters.End && takeover {
		event = adapters.Stop
	}
	if event != "" {
		d.signal(s, d.state.Step(s, event)...)
	}
	d.settle(s)
	return s, nil
}

func preTool(d *Daemon, r Request) (Reply, error) {
	main := r.Body["agent_id"] == nil
	event := ""
	if main {
		event = "turn"
	}
	s, err := d.arrive(r, event)
	if err != nil {
		return Reply{}, err
	}
	d.state.mu.Lock()
	s.ToolMS = platform.NowMS()
	s.Calls++
	d.state.mu.Unlock()
	tool, _ := r.Body["tool_name"].(string)
	input, _ := r.Body["tool_input"].(map[string]any)
	reply := d.guard.PreTool(s, tool, input)
	if main && !adapters.Denied(reply) {
		d.signal(s, d.state.Step(s, "tool_pre")...)
	}
	return Reply{Body: reply}, nil
}

func postTool(d *Daemon, r Request) (Reply, error) {
	sub := r.Body["agent_id"] != nil
	event := "tool_post"
	if sub {
		event = ""
	}
	s, err := d.arrive(r, event)
	if err != nil {
		return Reply{}, err
	}
	d.state.mu.Lock()
	s.ToolMS = platform.NowMS()
	d.state.mu.Unlock()
	if sub {
		return Reply{Body: M{}}, nil
	}
	entries := d.admit(s, d.state.Due(s, "interrupt"), d.o.Intent)
	if len(entries) == 0 {
		return Reply{Body: M{}}, nil
	}
	text := d.state.Take(s, entries)
	platform.Log("delivery.boundary", "agent", s.Agent, "messages", ids(entries))
	return Reply{Body: adapters.Inject(text), session: s, entries: entries, via: viaBoundary}, nil
}

// park holds a Stop hook open until the idle session has a message or a wake it may take, or the window ends.
func (d *Daemon) park(r Request, via string, seconds float64) (*Session, []Entry, string, error) {
	s, err := d.arrive(r, "stop")
	if err != nil {
		return nil, nil, "", err
	}
	event, _ := r.Body["hook_event_name"].(string)
	if event == "" {
		event = "Stop"
	}
	d.atStop(s, event)
	waiter := d.state.openWaiter(s, r.Done)
	d.signal(s, "waiter_open")
	platform.Log("daemon.waiter", "via", via, "agent", s.Agent, "seconds", seconds)
	defer func() {
		d.state.closeWaiter(waiter)
		d.signal(s, "waiter_closed")
	}()
	deadline := time.Now().Add(time.Duration(seconds * float64(time.Second)))
	for {
		entries := d.state.wait(waiter, s, deadline)
		if len(entries) == 0 {
			return s, nil, "", nil
		}
		if admitted := d.admit(s, entries, 0); len(admitted) > 0 {
			platform.Log("wake.rewake", "agent", s.Agent, "via", via, "messages", ids(admitted))
			return s, admitted, d.state.Take(s, admitted), nil
		}
		// Every entry it could take needs a claim the hub did not answer, so the next try waits for the hub.
		select {
		case <-time.After(min(hubTimeout, time.Until(deadline))):
		case <-d.hub.Stop:
			return s, nil, "", nil
		}
	}
}

func wait(d *Daemon, r Request) (Reply, error) {
	s, entries, text, err := d.park(r, viaRewake, d.o.WaitS)
	if err != nil || len(entries) == 0 {
		return Reply{Body: ""}, err
	}
	platform.Log("delivery.rewake", "agent", s.Agent, "messages", ids(entries))
	return Reply{Body: text, session: s, entries: entries, via: viaRewake}, nil
}

func linger(d *Daemon, r Request) (Reply, error) {
	s, entries, text, err := d.park(r, viaLinger, d.o.LingerS)
	if err != nil || len(entries) == 0 {
		return Reply{Body: M{}}, err
	}
	platform.Log("delivery.linger", "agent", s.Agent, "messages", ids(entries))
	return Reply{Body: M{"decision": "block", "reason": text}, session: s, entries: entries, via: viaLinger}, nil
}

func session(d *Daemon, r Request) (Reply, error) {
	harness := r.harness()
	event, _ := r.Body["hook_event_name"].(string)
	if !adapters.Built(harness, "presence") {
		_, err := d.arrive(r, adapters.Events[event])
		return Reply{Body: M{}}, err
	}
	sig := adapters.Presence(harness, r.Body)
	kind := ""
	if sig != nil {
		kind = sig.Kind
	}
	step := kind
	if kind == adapters.Limited || kind == adapters.Trouble {
		step = adapters.Stop
	}
	s, err := d.arrive(r, step)
	if err != nil {
		return Reply{Body: M{}}, err
	}
	d.state.mu.Lock()
	takeover := s.Takeover != ""
	d.state.mu.Unlock()
	switch {
	case kind == adapters.Limited || kind == adapters.Trouble:
		d.usageSignal(s, sig)
	case kind == adapters.End && !takeover:
		d.work.AtEnd(s)
	case event == "StopFailure":
		platform.Log("daemon.stop_failure", "agent", s.Agent, "error", r.Body["error"])
	}
	return Reply{Body: M{}}, nil
}

func statusLine(d *Daemon, r Request) (Reply, error) {
	s, err := d.arrive(r, "")
	if err != nil {
		return Reply{Body: M{}}, err
	}
	if sig := adapters.Presence(r.harness(), r.Body); sig != nil && sig.Kind == adapters.Usage {
		d.usageSignal(s, sig)
	}
	return Reply{Body: M{}}, nil
}

func prePush(d *Daemon, r Request) (Reply, error) {
	var updates []M
	for _, u := range list(r.Body["updates"]) {
		if m := obj(u); m != nil {
			updates = append(updates, m)
		}
	}
	remote := cmp.Or(str(r.Body["remote"]), "origin")
	return Reply{Body: d.guard.PrePush(str(r.Body["root"]), remote, updates)}, nil
}
