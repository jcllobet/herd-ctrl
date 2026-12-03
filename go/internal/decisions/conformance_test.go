package decisions

import (
	"encoding/json"
	"fmt"
	"math/rand"
	"os"
	"sort"
	"strconv"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// Port of test_conformance_conversation: the reference's conversation model (tests/models/conv.py) walked
// against the hub's decisions. Every step the model takes is replayed on the hub and the stored decision must
// match the model's state; every act the model forbids there must be refused.

const (
	modelRounds = 2 // conv.R
	modelQuota  = 2 // conv.B
	depth       = 12
	walkSteps   = 40
)

var (
	realMode  = map[string]string{"peers": "peers", "debate": "debate", "fcfs": "first_come", "pareto": "pareto"}
	modelMode = map[string]string{"peers": "peers", "debate": "debate", "first_come": "fcfs", "pareto": "pareto"}
	pre       = map[string]bool{"open": true, "context": true, "proposing": true}
)

// S is a state of the model. Sets of parties are sorted strings of letters, so S compares with ==.
type S struct {
	phase, mode, parties, present, ctx, prop, acc, msgs string
	rnd                                                 int
	argued, sugg, scores, decidedBy, decider            string
	modeChanges, vetoes                                 int
	outcome                                             string
	enforced                                            bool
	grok, standing, spoke                               string
}

type mv struct {
	a string
	t S
}

func letters(s string) []string {
	out := strings.Split(s, "")
	if s == "" {
		return nil
	}
	return out
}

func norm(ls []string) string {
	sort.Strings(ls)
	var out []string
	for i, l := range ls {
		if i == 0 || l != ls[i-1] {
			out = append(out, l)
		}
	}
	return strings.Join(out, "")
}

func plus(s string, l ...string) string { return norm(append(letters(s), l...)) }
func minus(s, l string) string          { return strings.ReplaceAll(s, l, "") }
func inter(a, b string) string {
	var out []string
	for _, l := range letters(a) {
		if strings.Contains(b, l) {
			out = append(out, l)
		}
	}
	return norm(out)
}
func superset(a, b string) bool { return inter(a, b) == b }

func used(s S, p string) int {
	for _, item := range strings.Split(s.msgs, ",") {
		if strings.HasPrefix(item, p) {
			n, _ := strconv.Atoi(item[1:])
			return n
		}
	}
	return 0
}

func spendModel(s S, p string) string {
	counts := map[string]int{}
	for _, item := range strings.Split(s.msgs, ",") {
		if item != "" {
			n, _ := strconv.Atoi(item[1:])
			counts[item[:1]] = n
		}
	}
	counts[p]++
	return msgsOf(counts)
}

func msgsOf(counts map[string]int) string {
	var out []string
	for p, n := range counts {
		if n > 0 {
			out = append(out, fmt.Sprintf("%s%d", p, n))
		}
	}
	sort.Strings(out)
	return strings.Join(out, ",")
}

func resetRound(s S) S {
	s.prop, s.acc, s.msgs, s.rnd, s.argued, s.sugg, s.standing = "", "", "", 0, "", "", s.parties
	return s
}

func agreeModel(s S, by, who string) S {
	s.phase, s.decidedBy, s.decider = "agreed", by, who
	return s
}

func initStates(modes []string) []S {
	var out []S
	for _, m := range modes {
		out = append(out, S{phase: "open", mode: m, parties: "AB", present: "AB", grok: "out", standing: "AB"})
	}
	return out
}

// nxt is conv.nxt, without ScoresNameALeader (the hub has no scorer to name one).
func nxt(s S) []mv {
	var out []mv
	if s.phase == "closed" || s.phase == "timed_out" {
		return nil
	}
	here, ctrl := inter(s.parties, s.present), "A"
	add := func(a string, t S) { out = append(out, mv{a, t}) }
	for _, p := range letters(s.parties) {
		t := s
		if strings.Contains(s.present, p) {
			t.present = minus(s.present, p)
			add("PeerGoesOffline:"+p, t)
		} else {
			t.present = plus(s.present, p)
			add("PeerComesBack:"+p, t)
		}
	}
	if s.phase == "open" || s.phase == "context" {
		for _, p := range letters(here) {
			if strings.Contains(s.ctx, p) {
				continue
			}
			t := s
			t.ctx = plus(s.ctx, p)
			t.phase = "context"
			if t.ctx == s.parties {
				t.phase = "proposing"
				if s.mode == "pareto" && s.scores == "" {
					t.scores = "pending"
				}
			}
			add("ShareContext:"+p, t)
		}
	}
	if s.grok == "out" && pre[s.phase] {
		t := s
		t.grok = "observer"
		add("GrokJoinsAsObserver:owners", t)
		joined := s
		joined.grok, joined.parties, joined.present = "party", plus(s.parties, "G"), plus(s.present, "G")
		if s.phase == "proposing" {
			joined.phase = "context"
		}
		if s.phase != "proposing" {
			joined.standing = plus(s.standing, "G")
			add("GrokJoinsAsParty:owners", joined)
		} else if superset(s.present, s.parties) {
			add("AllPartiesAgreeToAddGrokAsParty:parties", resetRound(joined))
		}
	}
	if s.phase == "proposing" {
		switch s.mode {
		case "peers":
			for _, p := range letters(here) {
				if used(s, p) < modelQuota && s.prop != p {
					t := s
					t.prop, t.acc, t.msgs, t.spoke = p, p, spendModel(s, p), plus(s.spoke, p)
					add("Propose:"+p, t)
				}
				if s.prop != "" && !strings.Contains(s.acc, p) {
					t := s
					t.acc = plus(s.acc, p)
					if t.acc == s.parties {
						t = agreeModel(t, "agents", "all")
					}
					add("Accept:"+p, t)
				}
				t := s
				t.phase = "escalated"
				add("PartyEscalates:"+p, t)
			}
		case "debate":
			for _, p := range letters(inter(here, s.standing)) {
				if !strings.Contains(s.argued, p) && s.rnd < modelRounds {
					argued := plus(s.argued, p)
					t := s
					if superset(argued, s.standing) {
						t.argued, t.rnd = "", s.rnd+1
					} else {
						t.argued = argued
					}
					t.spoke = plus(s.spoke, p)
					add("ArguePosition:"+p, t)
				}
				if !superset(s.spoke, minus(s.standing, p)) {
					continue
				}
				standing := minus(s.standing, p)
				t := s
				t.standing, t.argued = standing, minus(s.argued, p)
				if len(standing) == 1 {
					t = agreeModel(t, "agents", standing)
				} else if standing != "" && superset(t.argued, standing) {
					t.argued, t.rnd = "", s.rnd+1
				}
				add("Concede:"+p, t)
			}
			if s.rnd == modelRounds {
				t := s
				t.phase = "escalated"
				add("RoundsExhausted:hub", t)
			}
		case "fcfs":
			for _, p := range letters(minus(here, ctrl)) {
				if s.sugg != pending && used(s, p) < modelQuota {
					t := s
					t.sugg, t.msgs, t.spoke = pending, spendModel(s, p), plus(s.spoke, p)
					add("Suggest:"+p, t)
				}
			}
			if strings.Contains(s.present, ctrl) {
				if s.sugg == pending {
					t := s
					t.sugg = rejected
					add("ControllerRejectsSuggestion:"+ctrl, t)
					t.sugg = adopted
					add("ControllerAdoptsSuggestion:"+ctrl, t)
				} else {
					add("ControllerDecides:"+ctrl, agreeModel(s, "controller", ctrl))
				}
			}
		case "pareto":
			if s.scores == "pending" {
				t := s
				t.mode, t.scores = "peers", "tie"
				add("ScoresTie:scorer", t)
				t.scores = "none"
				add("ScoresUnavailable:hub", t)
			}
		}
		if s.modeChanges == 0 && superset(s.present, s.parties) {
			for _, m := range []string{"peers", "debate", "fcfs"} {
				if m != s.mode && s.mode != "pareto" {
					t := resetRound(s)
					t.mode, t.modeChanges = m, 1
					add("AllPartiesAgreeToChangeMode:parties", t)
				}
			}
		}
	}
	if pre[s.phase] {
		t := s
		switch {
		case !superset(s.present, s.parties):
			t.phase, t.outcome = "timed_out", "timed_out"
		case s.mode == "fcfs" && s.phase == "proposing" && s.sugg != pending:
			t = agreeModel(s, "controller", ctrl)
		default:
			t.phase = "escalated"
		}
		add("DeadlinePasses:hub", t)
		add("OwnersDecide:owners", agreeModel(s, "owner", "owners"))
	}
	if s.phase == "escalated" {
		add("OwnersDecide:owners", agreeModel(s, "owner", "owners"))
		add("OwnersSilentRuleDecides:hub", agreeModel(s, "rule", "rule"))
	}
	if s.phase == "agreed" {
		t := s
		t.phase = "vetoed"
		add("OwnerVetoes:owners", t)
		t.phase, t.outcome, t.enforced = "closed", "agreed", true
		add("RecordWrittenReportsSent:hub", t)
	}
	if s.phase == "vetoed" {
		if s.vetoes == 0 {
			t := resetRound(s)
			t.phase, t.vetoes, t.decidedBy, t.decider = "context", 1, "", ""
			if superset(s.ctx, s.parties) {
				t.phase = "proposing"
			}
			add("OwnerReopens:owners", t)
		}
		t := s
		t.phase, t.outcome = "closed", "vetoed"
		add("CloseAsVetoed:hub", t)
	}
	return out
}

func parts(a string) (string, string) { n, who, _ := strings.Cut(a, ":"); return n, who }

var invariants = map[string]func(s S) bool{
	"PeersNeedEveryone": func(s S) bool { return !(s.decidedBy == "agents" && s.mode == "peers") || s.acc == s.parties },
	"FirstComeLastWord": func(s S) bool {
		return !(s.mode == "fcfs" && (s.decidedBy == "agents" || s.decidedBy == "controller")) || s.decider == "A"
	},
	"SuggestionAnswered":  func(s S) bool { return !(s.decidedBy == "controller" && s.phase == "agreed") || s.sugg != pending },
	"DebateBounded":       func(s S) bool { return s.rnd <= modelRounds },
	"VetoedNeverEnforced": func(s S) bool { return !(s.outcome == "vetoed" && s.enforced) },
	"EveryoneHeardFirst": func(s S) bool {
		return !(s.decidedBy == "agents" || s.decidedBy == "controller") || superset(s.ctx, s.parties)
	},
	"ObserverNeverDecides": func(s S) bool { return !(s.grok == "observer" && s.decider == "G") },
	"NewcomerGetsATurn": func(s S) bool {
		return !(s.grok == "party" && s.phase == "proposing" && !strings.Contains(s.spoke, "G") && strings.Contains(s.standing, "G") &&
			((s.mode == "debate" && s.rnd >= modelRounds) || ((s.mode == "peers" || s.mode == "fcfs") && used(s, "G") >= modelQuota)))
	},
	"DebateWinnerStatedAPosition": func(s S) bool {
		return !(s.mode == "debate" && s.decidedBy == "agents") || strings.Contains(s.spoke, s.decider)
	},
	"DebateWinnerStillStanding": func(s S) bool { return !(s.mode == "debate" && s.decidedBy == "agents") || s.standing == s.decider },
}

var partyActs = map[string]bool{"ShareContext": true, "Propose": true, "Accept": true, "PartyEscalates": true,
	"ArguePosition": true, "Concede": true, "Suggest": true}

var steps = map[string]func(s S, a string, t S) bool{
	"OnlyPresentPartiesAct": func(s S, a string, t S) bool {
		n, who := parts(a)
		return !partyActs[n] || (strings.Contains(s.parties, who) && strings.Contains(s.present, who))
	},
	"OnlyStandingPartiesDebate": func(s S, a string, t S) bool {
		n, who := parts(a)
		return (n != "ArguePosition" && n != "Concede") || (strings.Contains(s.standing, who) && (n == "Concede" || !strings.Contains(s.argued, who)))
	},
	"JoinMidDecisionNeedsConsent": func(s S, a string, t S) bool {
		_, who := parts(a)
		return !(s.phase == "proposing" && len(t.parties) > len(s.parties)) || (who == "parties" && superset(s.present, s.parties))
	},
}

type pathStep struct {
	a string
	s S
}

type pred func(s S, a string, t S) bool

func actIs(name string, check func(t S) bool) pred {
	return func(s S, a string, t S) bool {
		n, _ := parts(a)
		return n == name && (check == nil || check(t))
	}
}

func phaseIs(p string) func(S) bool { return func(t S) bool { return t.phase == p } }

// witnessSeq is checker.witness_seq: the shortest path that passes steps matching preds in order.
func witnessSeq(modes []string, preds []pred) []pathStep {
	type node struct {
		s S
		k int
	}
	type back struct {
		from node
		a    string
		root bool
	}
	parent := map[node]back{}
	var queue []node
	for _, s := range initStates(modes) {
		n := node{s, 0}
		parent[n] = back{root: true}
		queue = append(queue, n)
	}
	for len(queue) > 0 {
		cur := queue[0]
		queue = queue[1:]
		for _, m := range nxt(cur.s) {
			k := cur.k
			if preds[k](cur.s, m.a, m.t) {
				k++
			}
			n := node{m.t, k}
			if _, seen := parent[n]; seen {
				continue
			}
			parent[n] = back{from: cur, a: m.a}
			if k == len(preds) {
				var p []pathStep
				x := n
				for !parent[x].root {
					p = append(p, pathStep{parent[x].a, x.s})
					x = parent[x].from
				}
				p = append(p, pathStep{"Init", x.s})
				for i, j := 0, len(p)-1; i < j; i, j = i+1, j-1 {
					p[i], p[j] = p[j], p[i]
				}
				return p
			}
			queue = append(queue, n)
		}
	}
	return nil
}

// shortestPaths is a path to every distinct transition within depth steps, each along its shortest path.
func shortestPaths() [][]pathStep {
	type back struct {
		from S
		a    string
		root bool
	}
	type end struct {
		mode, phase, a, tphase, grok string
	}
	parent, dist := map[S]back{}, map[S]int{}
	var queue []S
	for _, s := range initStates([]string{"peers", "debate", "fcfs", "pareto"}) {
		parent[s], dist[s] = back{root: true}, 0
		queue = append(queue, s)
	}
	var order []end
	ends := map[end]mv{}
	from := map[end]S{}
	for len(queue) > 0 {
		s := queue[0]
		queue = queue[1:]
		if dist[s] >= depth {
			continue
		}
		for _, m := range nxt(s) {
			e := end{s.mode, s.phase, m.a, m.t.phase, s.grok}
			if _, ok := ends[e]; !ok {
				ends[e], from[e] = m, s
				order = append(order, e)
			}
			if _, ok := dist[m.t]; !ok {
				dist[m.t], parent[m.t] = dist[s]+1, back{from: s, a: m.a}
				queue = append(queue, m.t)
			}
		}
	}
	var paths [][]pathStep
	for _, e := range order {
		p := []pathStep{{ends[e].a, ends[e].t}}
		x := from[e]
		for !parent[x].root {
			p = append(p, pathStep{parent[x].a, x})
			x = parent[x].from
		}
		p = append(p, pathStep{"Init", x})
		for i, j := 0, len(p)-1; i < j; i, j = i+1, j-1 {
			p[i], p[j] = p[j], p[i]
		}
		paths = append(paths, p)
	}
	return paths
}

type walk struct {
	t                *testing.T
	h                *hubtest.Hub
	clock            platform.FakeClock
	ids              map[string]string
	letterOf         map[string]string
	callers          map[string]*access.Caller
	space, thread, d string
	acts             int
}

type replayer struct {
	t     *testing.T
	h     *hubtest.Hub
	clock platform.FakeClock
	walks int
}

func newReplayer(t *testing.T) *replayer {
	for k, v := range policyEnv {
		t.Setenv(k, v)
	}
	t.Setenv("PASTOR_DECISION_QUOTA", strconv.Itoa(modelQuota))
	t.Setenv("PASTOR_DEBATE_ROUNDS", strconv.Itoa(modelRounds))
	clock := hubtest.Clock(t, openedMS)
	return &replayer{t, hubtest.Start(t, nil, registry.Register, network.Register, delivery.Register, Register), clock, 0}
}

func (r *replayer) newWalk(mode string) *walk {
	r.walks++
	n := r.walks
	w := &walk{t: r.t, h: r.h, clock: r.clock, space: fmt.Sprintf("github.com/conformance/walk%d", n),
		ids:      map[string]string{"A": fmt.Sprintf("jesus/codex#a%d", n), "B": fmt.Sprintf("jan/claude-code#b%d", n), "G": fmt.Sprintf("jesus/grok%d", n)},
		letterOf: map[string]string{}, callers: map[string]*access.Caller{}}
	r.h.Write(func(tx *store.Tx) error {
		for _, l := range []string{"A", "B", "G"} {
			id := w.ids[l]
			card := map[string]any{"agent": id, "owner": access.OwnerOf(id), "space": w.space, "kind": "local_harness"}
			role, signal := "agent", "session_start"
			if l == "G" {
				card["kind"], role, signal = "hosted_agent", "hosted", "webhook_healthy"
				card["reach"] = map[string]any{"inbound": []any{"webhook"}, "outbound": []any{"mcp_remote"}, "typical_reply_s": 60.0}
			}
			if _, err := registry.RegisterAgent(tx, card, role, ""); err != nil {
				return err
			}
			if _, err := registry.RecordSignal(tx, id, signal); err != nil {
				return err
			}
			w.letterOf[id] = l
			w.callers[l] = &access.Caller{Agent: id, Owner: access.OwnerOf(id), Role: role, Space: w.space}
		}
		t, err := delivery.OpenThread(tx, w.space, "discuss", "How do refund() changes land?", w.ids["A"], []string{w.ids["A"], w.ids["B"]}, nil, "")
		if err != nil {
			return err
		}
		w.thread = t.ID
		d, err := openDecision(tx, t.ID, w.space, "How do refund() changes land?", realMode[mode], "default")
		if err != nil {
			return err
		}
		w.d = d["id"].(string)
		return nil
	})
	return w
}

func (w *walk) stored() *state {
	var d *state
	w.h.DB.Read(func(tx *store.Tx) (err error) { d, err = get(tx, w.d, w.space); return })
	return d
}

func (w *walk) lettersOf(agents []string) string {
	var out []string
	for _, a := range agents {
		out = append(out, w.letterOf[a])
	}
	return norm(out)
}

// real reads the stored decision as a state of the model.
func (w *walk) real(scores string) S {
	w.t.Helper()
	var d *state
	var members []delivery.Participant
	var present []string
	var recorded int
	err := w.h.DB.Read(func(tx *store.Tx) error {
		var err error
		if d, err = get(tx, w.d, w.space); err != nil {
			return err
		}
		if members, err = delivery.Participants(tx, w.thread); err != nil {
			return err
		}
		for _, m := range members {
			if m.Role != "party" {
				continue
			}
			p, err := registry.PresenceOf(tx, m.Agent)
			if err != nil {
				return err
			}
			if p != registry.Offline {
				present = append(present, m.Agent)
			}
		}
		return tx.QueryRow(`SELECT count(*) FROM decision_records WHERE decision = ?`, w.d).Scan(&recorded)
	})
	if err != nil {
		w.t.Fatal(err)
	}
	if recorded > 1 {
		w.t.Fatal("a decision has at most one record")
	}
	var ps []string
	grok := "out"
	for _, m := range members {
		if m.Role == "party" {
			ps = append(ps, m.Agent)
		}
		if m.Agent == w.ids["G"] {
			grok = m.Role
		}
	}
	phase := wirePhase(d.Phase)
	if phase == "resolving" {
		phase = "proposing"
	}
	s := S{phase: phase, mode: modelMode[d.Mode], parties: w.lettersOf(ps), present: w.lettersOf(present),
		ctx: w.lettersOf(d.Ctx.sorted()), acc: w.lettersOf(d.Accepted.sorted()), rnd: d.Rnd, argued: w.lettersOf(d.Argued.sorted()),
		scores: scores, modeChanges: d.ModeChanges, vetoes: d.Reopens, enforced: recorded == 1, grok: grok,
		standing: w.lettersOf(d.Standing.sorted()), spoke: w.lettersOf(d.Spoke.sorted())}
	if d.Proposal != nil {
		s.prop = w.letterOf[d.Proposal.By]
	}
	counts := map[string]int{}
	for a, n := range d.QuotaUsed {
		counts[w.letterOf[a]] = n
	}
	s.msgs = msgsOf(counts)
	if d.SuggestionState != nil {
		s.sugg = *d.SuggestionState
	}
	if o := d.Outcome; o != nil {
		s.decidedBy = map[string]string{"parties": "agents", "owners": "owner"}[o.DecidedBy]
		if s.decidedBy == "" {
			s.decidedBy = o.DecidedBy
		}
		switch {
		case o.DecidedBy == "owners" || o.DecidedBy == "rule":
			s.decider = o.DecidedBy
		case o.Decider != nil:
			s.decider = w.letterOf[*o.Decider]
		default:
			s.decider = "all"
		}
	}
	switch {
	case d.ClosedAs != nil && *d.ClosedAs == "record":
		s.outcome = "agreed"
	case d.ClosedAs != nil:
		s.outcome = "vetoed"
	case d.Phase == timedOut:
		s.outcome = "timed_out"
	}
	return s
}

func (w *walk) act(letter, name string, extra map[string]any) error {
	w.acts++
	id := w.ids[letter]
	e := map[string]any{"id": fmt.Sprintf("01W%s%06d", w.d[len(w.d)-12:], w.acts), "from": id,
		"to": []any{map[string]any{"kind": "thread", "id": w.thread}}, "act": name, "text": letter + " " + name, "thread": w.thread}
	if name == "propose" || name == "argue" || name == "suggest" {
		e["data"] = []any{map[string]any{"schema": "plan@1", "value": map[string]any{"steps": []any{map[string]any{"step": 1,
			"agent": id, "does": letter + "'s change to refund()", "refs": []any{"src/payments.py#refund"}}}}}}
	}
	for k, v := range extra {
		e[k] = v
	}
	raw, _ := json.Marshal(e)
	return w.h.DB.Write(func(tx *store.Tx) error { _, err := decide(tx, w.callers[letter], raw); return err })
}

func (w *walk) owner(choice string) error {
	return w.h.DB.Write(func(tx *store.Tx) error { _, err := OwnerChoice(tx, "jesus", w.d, w.space, choice, nil); return err })
}

func (w *walk) join(role string, consenting string) error {
	var ids []string
	for _, l := range letters(consenting) {
		ids = append(ids, w.ids[l])
	}
	return w.h.DB.Write(func(tx *store.Tx) error { _, err := join(tx, w.thread, w.space, w.ids["G"], role, ids); return err })
}

func (w *walk) signal(letter string, online bool) error {
	signal := map[bool]map[bool]string{true: {true: "webhook_healthy", false: "webhook_fails_3x"},
		false: {true: "session_start", false: "session_end"}}[letter == "G"][online]
	return w.h.DB.Write(func(tx *store.Tx) error { _, err := registry.RecordSignal(tx, w.ids[letter], signal); return err })
}

func (w *walk) tick(until int64) error {
	if now := platform.NowMS(); until > now {
		w.clock.Advance(until - now)
	}
	return tick(w.h.DB)
}

const (
	silenceMS = 1_800_000
	windowMS  = 10_000
)

func (w *walk) apply(s S, a string, t S) error {
	name, who := parts(a)
	d := w.stored()
	byParty := map[string]string{"ShareContext": "share_context", "Propose": "propose", "PartyEscalates": "escalate",
		"ArguePosition": "argue", "Concede": "concede", "Suggest": "suggest", "ControllerAdoptsSuggestion": "adopt",
		"ControllerRejectsSuggestion": "reject", "ControllerDecides": "decide"}
	switch {
	case name == "PeerGoesOffline" || name == "PeerComesBack":
		return w.signal(who, name == "PeerComesBack")
	case byParty[name] != "":
		return w.act(who, byParty[name], nil)
	case name == "Accept":
		return w.act(who, "accept", map[string]any{"in_reply_to": *d.Proposal.Message})
	case name == "GrokJoinsAsObserver":
		return w.join("observer", "")
	case name == "GrokJoinsAsParty":
		return w.join("party", "")
	case name == "AllPartiesAgreeToAddGrokAsParty":
		return w.join("party", s.parties)
	case name == "AllPartiesAgreeToChangeMode":
		for _, p := range letters(s.parties) {
			mode := map[string]any{"schema": "mode@1", "value": map[string]any{"mode": realMode[t.mode]}}
			if err := w.act(p, "change_mode", map[string]any{"data": []any{mode}}); err != nil {
				return err
			}
		}
		return nil
	case name == "OwnersDecide" || name == "OwnerVetoes":
		return w.owner(map[bool]string{true: "decide", false: "veto"}[name == "OwnersDecide"])
	case name == "OwnerReopens":
		if err := w.owner("reopen"); err != nil {
			return err
		}
		if p := wirePhase(w.stored().Phase); p != "context" {
			w.t.Fatalf("a reopen returns to context exchange, not %s", p)
		}
		for _, p := range letters(t.ctx) {
			if err := w.act(p, "share_context", nil); err != nil {
				return err
			}
		}
		return nil
	case name == "DeadlinePasses":
		return w.tick(d.DeadlineMS)
	case name == "OwnersSilentRuleDecides":
		return w.tick(*d.EscalatedMS + silenceMS)
	case name == "RecordWrittenReportsSent":
		return w.tick(*d.AgreedMS + windowMS)
	case name == "CloseAsVetoed":
		if d.Vetoes > 1 {
			return w.tick(0)
		}
		return w.tick(*d.VetoedMS + silenceMS)
	case name == "RoundsExhausted" || name == "ScoresUnavailable" || name == "ScoresTie":
		return w.tick(0)
	}
	w.t.Fatalf("no mapping for the model action %s", a)
	return nil
}

var (
	partyProbes = [][2]string{{"share_context", "ShareContext"}, {"propose", "Propose"}, {"accept", "Accept"},
		{"escalate", "PartyEscalates"}, {"argue", "ArguePosition"}, {"concede", "Concede"}, {"suggest", "Suggest"},
		{"adopt", "ControllerAdoptsSuggestion"}, {"reject", "ControllerRejectsSuggestion"}, {"decide", "ControllerDecides"}}
	ownerProbes = [][2]string{{"decide", "OwnersDecide"}, {"veto", "OwnerVetoes"}, {"reopen", "OwnerReopens"}}
	refusals    = map[string]bool{"act_not_allowed": true, "invalid_state": true, "forbidden": true}
)

func (w *walk) refuses(what string, err error) {
	w.t.Helper()
	pe, ok := err.(*platform.Error)
	if !ok || !refusals[pe.Code] {
		w.t.Fatalf("the hub accepted %s, which the model forbids here (%v)", what, err)
	}
}

func (w *walk) probe(s S) {
	offered := map[string]bool{}
	for _, m := range nxt(s) {
		offered[m.a] = true
	}
	d, before := w.stored(), w.real(s.scores)
	for _, p := range letters(inter(s.parties, s.present)) {
		for _, probe := range partyProbes {
			if offered[probe[1]+":"+p] {
				continue
			}
			extra := map[string]any{}
			if probe[0] == "accept" && d.Proposal != nil {
				extra["in_reply_to"] = *d.Proposal.Message
			}
			w.refuses(probe[0]+" by "+p, w.act(p, probe[0], extra))
		}
	}
	for _, probe := range ownerProbes {
		if !offered[probe[1]+":owners"] {
			w.refuses("an owner's "+probe[0], w.owner(probe[0]))
		}
	}
	if s.grok == "observer" {
		w.refuses("share_context by the observer G", w.act("G", "share_context", nil))
	}
	if after := w.real(s.scores); after != before {
		w.t.Fatalf("refused acts changed the decision:\n%+v\n%+v", before, after)
	}
}

func (w *walk) drain() {
	for i := 0; i < 8; i++ {
		d := w.stored()
		if d.Phase == closed || d.Phase == timedOut {
			if made := w.h.Scalar(`SELECT count(*) FROM events WHERE type = 'decision.made' AND thread = ?`, w.thread).(int64); made > 1 {
				w.t.Fatal("a decision is recorded once")
			}
			return
		}
		if err := w.tick(max(d.DeadlineMS, platform.NowMS()+silenceMS+windowMS)); err != nil {
			w.t.Fatal(err)
		}
	}
	w.t.Fatalf("the decision is still %s after the hub's clock ran out every budget", w.stored().Phase)
}

func trace(path []pathStep, last string) string {
	var lines []string
	for i, p := range path {
		lines = append(lines, fmt.Sprintf("  %d. %s -> %+v", i, p.a, p.s))
	}
	return "model path:\n" + strings.Join(lines, "\n") + "\n  (failed at " + last + ")"
}

func (r *replayer) replay(path []pathStep) {
	r.t.Helper()
	s := path[0].s
	w := r.newWalk(s.mode)
	if got := w.real(s.scores); got != s {
		r.t.Fatalf("the decision opens as the model starts:\n%+v\n%+v", got, s)
	}
	before := s
	for _, p := range path[1:] {
		if err := w.apply(s, p.a, p.s); err != nil {
			r.t.Fatalf("the hub refused %s, which the model allows: %v\n%s", p.a, err, trace(path, p.a))
		}
		after := w.real(p.s.scores)
		if after != p.s {
			r.t.Fatalf("after %s the stored decision differs from the model:\n real  %+v\n model %+v\n%s", p.a, after, p.s, trace(path, p.a))
		}
		for name, holds := range invariants {
			if !holds(after) {
				r.t.Fatalf("%s breaks on the stored decision after %s\n%s", name, p.a, trace(path, p.a))
			}
		}
		for name, holds := range steps {
			if !holds(before, p.a, after) {
				r.t.Fatalf("%s breaks on the step %s\n%s", name, p.a, trace(path, p.a))
			}
		}
		s, before = p.s, after
	}
	w.probe(s)
	w.drain()
}

func TestNamedScenariosFromTheStatecharts(t *testing.T) {
	scenarios := map[string]struct {
		mode  string
		preds []pred
	}{
		"peers agree: every party accepts one proposal":             {"peers", []pred{actIs("Accept", phaseIs("agreed"))}},
		"peers time out and escalate to owners":                     {"peers", []pred{actIs("DeadlinePasses", phaseIs("escalated"))}},
		"a peer goes offline and the conversation times out":        {"peers", []pred{actIs("DeadlinePasses", phaseIs("timed_out"))}},
		"debate deadlock: rounds run out, escalates, owners decide": {"debate", []pred{actIs("RoundsExhausted", nil), actIs("OwnersDecide", nil)}},
		"debate ends by concession":                                 {"debate", []pred{actIs("Concede", phaseIs("agreed"))}},
		"first-come suggestion rejected, then controller decides": {"fcfs",
			[]pred{actIs("ControllerRejectsSuggestion", nil), actIs("ControllerDecides", nil)}},
		"first-come suggestion adopted": {"fcfs", []pred{actIs("ControllerAdoptsSuggestion", nil)}},
		"owner vetoes, reopens, and a new decision is recorded": {"peers",
			[]pred{actIs("OwnerVetoes", nil), actIs("OwnerReopens", nil), actIs("RecordWrittenReportsSent", nil)}},
		"owner vetoes and the conversation closes as vetoed": {"peers", []pred{actIs("OwnerVetoes", nil), actIs("CloseAsVetoed", nil)}},
		"Grok joins as a party and must accept too": {"peers", []pred{actIs("GrokJoinsAsParty", nil),
			func(s S, a string, t S) bool { return a == "Accept:G" && t.phase == "agreed" }}},
		"Grok joins a debate as a full party and wins it": {"debate", []pred{func(s S, a string, t S) bool {
			return t.decider == "G" && t.decidedBy == "agents"
		}}},
		"three-way debate: one concedes, debate goes on, then a winner": {"debate", []pred{
			func(s S, a string, t S) bool {
				return strings.HasPrefix(a, "Concede") && len(t.parties) == 3 && t.phase == "proposing"
			},
			actIs("Concede", phaseIs("agreed"))}},
		"Grok joins as a party in first-come and suggests": {"fcfs", []pred{func(s S, a string, t S) bool { return a == "Suggest:G" }}},
		"Grok joins as observer in first-come mode":        {"fcfs", []pred{actIs("GrokJoinsAsObserver", nil)}},
		"mode changed mid-conversation from peers to debate": {"peers", []pred{actIs("AllPartiesAgreeToChangeMode",
			func(t S) bool { return t.mode == "debate" })}},
		"pareto scores unavailable, falls back to peers":     {"pareto", []pred{actIs("ScoresUnavailable", nil)}},
		"owners silent, rule decides provisionally":          {"peers", []pred{actIs("OwnersSilentRuleDecides", nil)}},
		"Grok joins mid-decision with every party's consent": {"peers", []pred{actIs("AllPartiesAgreeToAddGrokAsParty", nil)}},
		"a party that proposed in peers wins the debate it switched to without arguing again": {"peers", []pred{actIs("Propose", nil),
			actIs("AllPartiesAgreeToChangeMode", func(t S) bool { return t.mode == "debate" }), actIs("Concede", phaseIs("agreed"))}},
	}
	r := newReplayer(t)
	for name, sc := range scenarios {
		path := witnessSeq([]string{sc.mode}, sc.preds)
		if path == nil {
			t.Fatalf("the model no longer reaches: %s", name)
		}
		r.replay(path)
	}
}

func TestEveryTransitionWithinTwelveStepsAlongItsShortestPath(t *testing.T) {
	paths := shortestPaths()
	if len(paths) <= 500 {
		t.Fatalf("only %d paths", len(paths))
	}
	r := newReplayer(t)
	for _, p := range paths {
		r.replay(p)
	}
}

func TestSeededRandomWalks(t *testing.T) {
	seed := rand.Int63()
	if s := os.Getenv("PASTOR_CONFORMANCE_SEED"); s != "" {
		seed, _ = strconv.ParseInt(s, 10, 64)
	}
	walks := 120
	if s := os.Getenv("PASTOR_CONFORMANCE_WALKS"); s != "" {
		walks, _ = strconv.Atoi(s)
	}
	t.Logf("conversation conformance: %d random walks, seed %d (PASTOR_CONFORMANCE_SEED=%d repeats them)", walks, seed, seed)
	rng := rand.New(rand.NewSource(seed))
	inits := initStates([]string{"peers", "debate", "fcfs", "pareto"})
	r := newReplayer(t)
	for i := 0; i < walks; i++ {
		s := inits[rng.Intn(len(inits))]
		path := []pathStep{{"Init", s}}
		for j := 0; j < walkSteps; j++ {
			options := nxt(s)
			if len(options) == 0 {
				break
			}
			m := options[rng.Intn(len(options))]
			s = m.t
			path = append(path, pathStep{m.a, m.t})
		}
		r.replay(path)
	}
}
