package delivery

// The reference's test_conformance_delivery: a small model of one message to one recipient (tests/models/
// delivery.py), every edge of it within depth 12 and seeded random walks, replayed on the real delivery code.

import (
	"fmt"
	"math/rand"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	modelTTL    = 3
	walkDepth   = 12
	randomWalks = 150
	tickMS      = 60_000
	ttlMS       = modelTTL*tickMS + tickMS/2
	replyMS     = 10 * tickMS
	dayMS       = 24 * 60 * tickMS
	sender      = "jesus/codex#1"
)

type mstate struct {
	kind, life, daemon, msg string
	age, attempts           int
	told, twice, nudged     bool
}

type medge struct {
	action string
	to     mstate
}

func initStates() []mstate {
	return []mstate{{kind: "local", life: "idle", daemon: "up", msg: "sent"}, {kind: "local", life: "in_tool", daemon: "up", msg: "sent"},
		{kind: "local", life: "offline", daemon: "up", msg: "sent"}, {kind: "hosted", life: "sleeping", daemon: "n/a", msg: "sent"},
		{kind: "hosted", life: "offline", daemon: "n/a", msg: "sent"}}
}

func modelNext(s mstate) []medge {
	var out []medge
	with := func(action string, f func(*mstate)) {
		t := s
		f(&t)
		out = append(out, medge{action, t})
	}
	done := s.msg == "acked" || s.msg == "expired" || s.msg == "unanswered"
	var life [][2]string
	if s.kind == "local" {
		life = map[string][][2]string{"idle": {{"OwnerSendsPrompt", "thinking"}, {"SessionEnds", "offline"}},
			"thinking": {{"ToolStarts", "in_tool"}, {"TurnEnds", "idle"}}, "in_tool": {{"ToolFinishes", "thinking"}},
			"offline": {{"SessionStarts", "idle"}}}[s.life]
		if s.daemon == "up" {
			with("DaemonCrashes", func(t *mstate) { t.daemon = "down" })
		} else {
			with("SupervisorRestartsDaemon", func(t *mstate) { t.daemon = "up" })
		}
	} else {
		life = map[string][][2]string{"sleeping": {{"AgentGoesOffline", "offline"}}, "offline": {{"AgentComesOnline", "sleeping"}},
			"thinking": {{"AgentFinishesRun", "sleeping"}}}[s.life]
	}
	if !done || s.life != "offline" {
		for _, l := range life {
			with(l[0], func(t *mstate) { t.life = l[1] })
		}
	}
	if s.msg == "sent" {
		if s.kind == "local" && s.daemon == "up" {
			if s.life == "thinking" {
				with("InjectedAtToolBoundary", func(t *mstate) { t.msg, t.attempts = "delivered", s.attempts+1 })
				if s.attempts == 0 {
					with("HookTimesOutAnswerLost", func(t *mstate) { t.attempts = s.attempts + 1 })
				}
			}
			if s.life == "idle" {
				with("IdleWaiterWakesSession", func(t *mstate) { t.msg, t.life, t.attempts = "delivered", "thinking", s.attempts+1 })
			}
		}
		if s.kind == "hosted" && s.life == "sleeping" {
			with("WebhookWakesAgent", func(t *mstate) { t.msg, t.life, t.attempts = "delivered", "thinking", s.attempts+1 })
			if s.attempts == 0 {
				with("WebhookFailsRetryLater", func(t *mstate) { t.attempts = s.attempts + 1 })
			}
		}
		if s.age < modelTTL {
			with("TimePasses", func(t *mstate) { t.age = s.age + 1 })
		} else {
			with("TtlExpiresSenderTold", func(t *mstate) { t.msg, t.told = "expired", true })
		}
	}
	if s.msg == "delivered" {
		if s.kind == "local" && s.daemon == "up" && s.life == "thinking" {
			with("ResentBeforeSeenSameId", func(t *mstate) { t.twice = true })
		}
		if s.life == "thinking" {
			with("ModelReadsIt", func(t *mstate) { t.msg = "read" })
		}
	}
	if s.msg == "read" && s.life == "thinking" {
		with("RecipientReplies", func(t *mstate) { t.msg = "acked" })
	}
	if (s.msg == "delivered" || s.msg == "read") && (s.life == "idle" || s.life == "sleeping") {
		if !s.nudged {
			with("ReplyDeadlineNudgeWakesAgain", func(t *mstate) { t.life, t.nudged = "thinking", true })
		} else {
			with("ReplyDeadlinePassesSenderTold", func(t *mstate) { t.msg, t.told = "unanswered", true })
		}
	}
	return out
}

type mstep struct {
	action string
	state  mstate
}

var (
	presenceOfLife = map[string]string{"idle": "idle", "thinking": "busy_interruptible", "in_tool": "busy_uninterruptible",
		"offline": "offline", "sleeping": "asleep"}
	setupSignals = map[string][]string{"local idle": {"session_start"}, "local in_tool": {"session_start", "prompt", "tool_start"},
		"local offline": nil, "hosted sleeping": {"webhook_healthy"}, "hosted offline": nil}
	unseen = map[string]bool{"DaemonCrashes": true, "SupervisorRestartsDaemon": true, "HookTimesOutAnswerLost": true,
		"WebhookFailsRetryLater": true}
)

type world struct {
	t               *testing.T
	db              *store.DB
	clock           platform.FakeClock
	kind, recipient string
	sender, caller  *access.Caller
	message         *Message
}

func (w *world) write(f func(tx *store.Tx) error) error { return w.db.Write(f) }

func (w *world) must(f func(tx *store.Tx) error) {
	w.t.Helper()
	if err := w.write(f); err != nil {
		w.t.Fatal(err)
	}
}

func joinWorld(tx *store.Tx, agent, owner, kind string) (*access.Caller, error) {
	role := "agent"
	if kind == "hosted_agent" {
		role = "hosted"
	}
	if err := access.Found(tx, owner); err != nil {
		return nil, err
	}
	token, err := registry.RegisterAgent(tx, map[string]any{"agent": agent, "owner": owner, "space": "demo", "kind": kind}, role, "")
	if err != nil {
		return nil, err
	}
	return access.Authenticate(tx, token)
}

func newWorld(t *testing.T, db *store.DB, clock platform.FakeClock, first mstate) *world {
	w := &world{t: t, db: db, clock: clock, kind: first.kind, recipient: map[string]string{"local": "jan/claude-code#1",
		"hosted": "jan/grok"}[first.kind]}
	cardKind := map[string]string{"local": "local_harness", "hosted": "hosted_agent"}[first.kind]
	w.must(func(tx *store.Tx) (err error) {
		if w.sender, err = joinWorld(tx, sender, "jesus", "local_harness"); err != nil {
			return err
		}
		if _, err = registry.RecordSignal(tx, sender, "session_start"); err != nil {
			return err
		}
		if w.caller, err = joinWorld(tx, w.recipient, "jan", cardKind); err != nil {
			return err
		}
		for _, s := range setupSignals[first.kind+" "+first.life] {
			if _, err = registry.RecordSignal(tx, w.recipient, s); err != nil {
				return err
			}
		}
		ttl, by := int64(start+ttlMS), int64(start+replyMS)
		sent, err := Send(tx, w.sender, &Envelope{ID: platform.NewID(""), From: sender, To: []Address{{"agent", w.recipient}},
			Act: "ask", Text: "Which test database do the refunds tests use?", TTLMS: &ttl, ReplyByMS: &by})
		if err == nil {
			w.message = sent.Message
		}
		return err
	})
	return w
}

func (w *world) signal(name string) {
	w.must(func(tx *store.Tx) error { _, err := registry.RecordSignal(tx, w.recipient, name); return err })
}

func (w *world) mark(state, via string) error {
	return w.write(func(tx *store.Tx) error { _, err := Mark(tx, w.caller, w.message.ID, state, via); return err })
}

func (w *world) tick(ms int64) {
	w.clock.Advance(ms)
	if err := expireDue(w.db); err != nil {
		w.t.Fatal(err)
	}
}

func (w *world) do(action string) {
	switch action {
	case "SessionStarts":
		w.signal("session_start")
	case "OwnerSendsPrompt":
		w.signal("prompt")
	case "ToolStarts":
		w.signal("tool_start")
	case "ToolFinishes":
		w.signal("tool_end")
	case "TurnEnds":
		w.signal("turn_end")
	case "SessionEnds":
		w.signal("session_end")
	case "AgentGoesOffline":
		w.signal("webhook_fails_3x")
	case "AgentComesOnline":
		w.signal("webhook_healthy")
	case "AgentFinishesRun":
		w.signal("run_end")
	case "InjectedAtToolBoundary", "ResentBeforeSeenSameId":
		if err := w.mark("delivered", "tool_boundary_hook"); err != nil {
			w.t.Fatal(action, err)
		}
	case "IdleWaiterWakesSession":
		if err := w.mark("delivered", "rewake_waiter"); err != nil {
			w.t.Fatal(action, err)
		}
		w.signal("prompt")
	case "WebhookWakesAgent":
		w.signal("wake")
		w.must(func(tx *store.Tx) error { _, err := Inbox(tx, w.caller, nil, "", "webhook"); return err })
	case "ModelReadsIt":
		if err := w.mark("read", ""); err != nil {
			w.t.Fatal(action, err)
		}
	case "RecipientReplies":
		w.must(func(tx *store.Tx) error {
			id := w.message.ID
			_, err := Send(tx, w.caller, &Envelope{ID: platform.NewID(""), From: w.recipient, Act: "answer",
				To: []Address{{"agent", sender}}, Text: "SQLite in a temp dir", InReplyTo: &id})
			return err
		})
	case "TimePasses", "TtlExpiresSenderTold":
		w.tick(tickMS)
	case "ReplyDeadlineNudgeWakesAgain":
		w.tick(max(0, *w.message.ReplyByMS-platform.NowMS()))
		w.signal(map[string]string{"local": "prompt", "hosted": "wake"}[w.kind])
	case "ReplyDeadlinePassesSenderTold":
		w.tick(NudgeGraceMS)
	}
}

type seen struct {
	state, presence string
	told            []string
	copies          int
}

func (w *world) read() seen {
	var s seen
	w.must(func(tx *store.Tx) error {
		rows, err := tx.Query(`SELECT type, json_extract(data, '$.message'), json_extract(data, '$.recipient'),
			json_extract(data, '$.state'), json_extract(data, '$.id'), json_extract(data, '$.from'), json_extract(data, '$.to'),
			json_extract(data, '$.data[0].value.notice'), json_extract(data, '$.data[0].value.message')
			FROM events WHERE type IN ('message.sent', 'receipt.updated') ORDER BY id`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var typ string
			var message, recipient, state, id, from, to, notice, about *string
			rows.Scan(&typ, &message, &recipient, &state, &id, &from, &to, &notice, &about)
			switch {
			case typ == "receipt.updated" && *message == w.message.ID && *recipient == w.recipient:
				s.state = *state
			case typ == "message.sent" && *id == w.message.ID:
				s.copies++
			case typ == "message.sent" && *from == access.Hub && *to == `[{"kind":"agent","id":"`+sender+`"}]` && about != nil &&
				*about == w.message.ID:
				s.told = append(s.told, *notice)
			}
		}
		s.presence, err = registry.PresenceOf(tx, w.recipient)
		return err
	})
	return s
}

func refusedWith(err error) bool {
	pe, ok := err.(*platform.Error)
	return ok && pe.Code == "invalid_state"
}

func describe(path []mstep, i int) string {
	var actions []string
	for _, s := range path[1 : i+1] {
		actions = append(actions, s.action)
	}
	return fmt.Sprintf("after %s from %+v", strings.Join(actions, " -> "), path[0].state)
}

func toldOnce(s seen) bool {
	return (s.state != "expired" && s.state != "unanswered") || (len(s.told) == 1 && s.told[0] == s.state)
}

type walker struct {
	t        *testing.T
	template []byte
	dir      string
	walked   int
}

func newWalker(t *testing.T) *walker {
	dir := t.TempDir()
	path := filepath.Join(dir, "template.db")
	db, err := store.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	db.Close()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return &walker{t: t, template: raw, dir: dir}
}

func (wk *walker) walk(path []mstep) {
	t := wk.t
	wk.walked++
	file := filepath.Join(wk.dir, fmt.Sprintf("walk%d.db", wk.walked))
	if err := os.WriteFile(file, wk.template, 0o600); err != nil {
		t.Fatal(err)
	}
	db, err := store.Open(file)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		db.Close()
		for _, suffix := range []string{"", "-wal", "-shm"} {
			os.Remove(file + suffix)
		}
	}()
	clock := platform.SetFakeClock(start)
	defer clock.Stop()
	w := newWorld(t, db, clock, path[0].state)
	before := w.read()
	wk.check(path, 0, path[0].state, before, before, w)
	for i, s := range path[1:] {
		w.do(s.action)
		after := w.read()
		wk.check(path, i+1, s.state, before, after, w)
		before = after
	}
	w.tick(dayMS)
	w.tick(dayMS)
	end := w.read()
	if end.state != "acked" && end.state != "expired" && end.state != "unanswered" {
		t.Fatalf("CanAlwaysFinish %s; hub shows %+v", describe(path, len(path)-1), end)
	}
	if !toldOnce(end) {
		t.Fatalf("NeverLostSilently after the clock ran out %s; hub shows %+v", describe(path, len(path)-1), end)
	}
}

func (wk *walker) check(path []mstep, i int, s mstate, before, after seen, w *world) {
	t := wk.t
	t.Helper()
	why := describe(path, i)
	switch {
	case after.state != s.msg:
		t.Fatalf("receipt is %s, model says %s, %s", after.state, s.msg, why)
	case after.presence != presenceOfLife[s.life]:
		t.Fatalf("presence %s differs from the model's %s, %s", after.presence, s.life, why)
	case after.copies != 1:
		t.Fatalf("a repeated id created a second message, %s", why)
	case !toldOnce(after):
		t.Fatalf("NeverLostSilently: the sender is told exactly once, %s: %+v", why, after)
	case before.state == "sent" && after.state == "delivered" && before.presence == "offline":
		t.Fatalf("NoDeliveryWhileOffline, %s", why)
	}
	if after.state == "sent" {
		if !refusedWith(w.mark("read", "")) {
			t.Fatalf("read before delivered must be refused, %s", why)
		}
		if after.presence == "offline" && !refusedWith(w.mark("delivered", "tool_boundary_hook")) {
			t.Fatalf("NoDeliveryWhileOffline: the hub must refuse the report, %s", why)
		}
	}
	if after.state == "sent" && w.message.TTLMS == nil || (after.state == "delivered" || after.state == "read") && w.message.ReplyByMS == nil {
		t.Fatalf("CanAlwaysFinish: an open receipt has a deadline, %s", why)
	}
}

// edgePaths is a shortest path to every edge of the model within the depth, one per distinct sequence of
// actions the hub sees.
func edgePaths() [][]mstep {
	parent := map[mstate]mstep{}
	depth := map[mstate]int{}
	var frontier []mstate
	for _, s := range initStates() {
		depth[s] = 0
		frontier = append(frontier, s)
	}
	var order []mstate
	for len(frontier) > 0 {
		var next []mstate
		for _, s := range frontier {
			order = append(order, s)
			for _, e := range modelNext(s) {
				if _, ok := depth[e.to]; !ok {
					depth[e.to] = depth[s] + 1
					parent[e.to] = mstep{e.action, s}
					next = append(next, e.to)
				}
			}
		}
		frontier = next
	}
	pathTo := func(s mstate) []mstep {
		var rev []mstep
		for depth[s] > 0 {
			p := parent[s]
			rev = append(rev, mstep{p.action, s})
			s = p.state
		}
		out := []mstep{{"Init", s}}
		for i := len(rev) - 1; i >= 0; i-- {
			out = append(out, rev[i])
		}
		return out
	}
	keys := map[string]bool{}
	var paths [][]mstep
	for _, s := range order {
		if depth[s] >= walkDepth {
			continue
		}
		for _, e := range modelNext(s) {
			path := append(pathTo(s), mstep{e.action, e.to})
			key := path[0].state.kind + path[0].state.life
			for _, st := range path[1:] {
				if !unseen[st.action] {
					key += "," + st.action
				}
			}
			if !keys[key] {
				keys[key] = true
				paths = append(paths, path)
			}
		}
	}
	return paths
}

func TestEveryModelEdgeWithinDepth12HoldsOnTheRealHub(t *testing.T) {
	t.Setenv("PASTOR_LOG", "off")
	paths := edgePaths()
	if len(paths) < 500 {
		t.Fatalf("only %d paths", len(paths))
	}
	wk := newWalker(t)
	for _, p := range paths {
		wk.walk(p)
	}
}

func TestSeededRandomWalksHoldOnTheRealHub(t *testing.T) {
	t.Setenv("PASTOR_LOG", "off")
	seed, err := strconv.ParseInt(os.Getenv("PASTOR_SEED"), 10, 64)
	if err != nil {
		seed = rand.Int63()
	}
	t.Logf("delivery conformance: random walks with PASTOR_SEED=%d", seed)
	rng := rand.New(rand.NewSource(seed))
	wk := newWalker(t)
	starts := initStates()
	for i := 0; i < randomWalks; i++ {
		s := starts[rng.Intn(len(starts))]
		path := []mstep{{"Init", s}}
		for d := 0; d < walkDepth; d++ {
			options := modelNext(s)
			if len(options) == 0 {
				break
			}
			e := options[rng.Intn(len(options))]
			s = e.to
			path = append(path, mstep{e.action, s})
		}
		wk.walk(path)
	}
}
