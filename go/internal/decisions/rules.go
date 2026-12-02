package decisions

import (
	"encoding/json"
	"fmt"
	"slices"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// The decision's rules, ported from hub/decisions/rules.py: pure moves of a decision's state, every phase change
// taken on the decision chart. A refused act returns an error and leaves the state it was given untouched.

const (
	open      = "open"
	context   = "context"
	escalated = "escalated"
	agreed    = "agreed"
	vetoed    = "vetoed"
	closed    = "closed"
	timedOut  = "timed_out"
	pending   = "pending"
	adopted   = "adopted"
	rejected  = "rejected"
)

var (
	decision      = chart.Load("decision")
	partyLimit    = map[string]int{"peers": 5, "debate": 4, "first_come": 8, "pareto": 5}
	switchable    = []string{"peers", "debate", "first_come"}
	stricterFirst = []string{"debate", "peers", "first_come", "pareto"}
	modes         = []string{"peers", "debate", "first_come", "pareto"}
)

func resolving(mode string) string { return "resolving." + mode }

func wirePhase(phase string) string { p, _, _ := strings.Cut(phase, "."); return p }

func beforeResolving(phase string) bool { return phase == open || phase == context }

type set map[string]bool

func setOf(names ...string) set {
	s := set{}
	for _, n := range names {
		s[n] = true
	}
	return s
}

func (s set) has(n string) bool { return s[n] }

func (s set) with(n string) set {
	out := s.clone()
	out[n] = true
	return out
}

func (s set) without(n string) set {
	out := s.clone()
	delete(out, n)
	return out
}

func (s set) clone() set {
	out := set{}
	for k := range s {
		out[k] = true
	}
	return out
}

func (s set) covers(names []string) bool {
	for _, n := range names {
		if !s[n] {
			return false
		}
	}
	return true
}

func (s set) sorted() []string {
	out := []string{}
	for k := range s {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

func (s set) MarshalJSON() ([]byte, error) { return json.Marshal(s.sorted()) }

func (s *set) UnmarshalJSON(raw []byte) error {
	var names []string
	if err := json.Unmarshal(raw, &names); err != nil {
		return err
	}
	*s = setOf(names...)
	return nil
}

type Offer struct {
	By      string  `json:"by"`
	Message *string `json:"message"`
	Plan    []any   `json:"plan"`
}

type Outcome struct {
	DecidedBy   string  `json:"decided_by"`
	Decider     *string `json:"decider"`
	Provisional bool    `json:"provisional"`
	Plan        []any   `json:"plan"`
	Source      *string `json:"source"`
}

type act struct {
	id, actor, name, text string
	plan                  []any
	mode                  string
	step                  int64
	inReplyTo             *string
	hasData               bool
}

type facts struct {
	parties         []string
	present         set
	now, freshDeadl int64
}

// state is a decision: its columns, and the round's working state rules.py keeps in the state column.
type state struct {
	ID, Thread, Question, Mode, ModeSetBy, Phase  string
	Controller                                    *string
	PerPartyMessages, Rounds, Vetoes, ModeChanges int
	DeadlineMS                                    int64
	QuotaUsed                                     map[string]int
	Standing                                      set
	EscalatedMS                                   *int64
	extra
}

// extra is the state column, as rules.to_state writes it.
type extra struct {
	Space           string            `json:"space"`
	Ctx             set               `json:"ctx"`
	Proposal        *Offer            `json:"proposal"`
	Accepted        set               `json:"accepted"`
	Rnd             int               `json:"rnd"`
	Argued          set               `json:"argued"`
	Spoke           set               `json:"spoke"`
	Positions       map[string]*Offer `json:"positions"`
	Suggestion      *Offer            `json:"suggestion"`
	SuggestionState *string           `json:"suggestion_state"`
	Plan            *Offer            `json:"plan"`
	Votes           map[string]string `json:"votes"`
	Latest          *Offer            `json:"latest"`
	Outcome         *Outcome          `json:"outcome"`
	AgreedMS        *int64            `json:"agreed_ms"`
	VetoedMS        *int64            `json:"vetoed_ms"`
	Reopens         int               `json:"reopens"`
	ClosedAs        *string           `json:"closed_as"`
}

func (d *state) clone() *state {
	c := *d
	c.QuotaUsed = map[string]int{}
	for k, v := range d.QuotaUsed {
		c.QuotaUsed[k] = v
	}
	c.Standing, c.Ctx, c.Accepted, c.Argued, c.Spoke = d.Standing.clone(), d.Ctx.clone(), d.Accepted.clone(), d.Argued.clone(), d.Spoke.clone()
	c.Positions = map[string]*Offer{}
	for k, v := range d.Positions {
		c.Positions[k] = v
	}
	c.Votes = map[string]string{}
	for k, v := range d.Votes {
		c.Votes[k] = v
	}
	return &c
}

func ptr[T any](v T) *T { return &v }

func checkLimit(mode string, parties []string) error {
	if n := len(parties); n < 2 || n > partyLimit[mode] {
		return platform.Errorf("invalid_input", "Debate holds up to 4 positions, peers and pareto up to 5, first come up to 8 (D19).",
			"a %s decision takes 2 to %d parties, not %d", mode, partyLimit[mode], n)
	}
	return nil
}

func opened(id, thread, space, question, mode, modeSetBy string, parties []string, perParty, rounds int, deadline int64) (*state, error) {
	if err := checkLimit(mode, parties); err != nil {
		return nil, err
	}
	d := &state{ID: id, Thread: thread, Question: question, Mode: mode, ModeSetBy: modeSetBy, Phase: decision.Initial,
		PerPartyMessages: perParty, Rounds: rounds, DeadlineMS: deadline, QuotaUsed: map[string]int{}, Standing: setOf(parties...),
		extra: extra{Space: space, Ctx: set{}, Accepted: set{}, Argued: set{}, Spoke: set{}, Positions: map[string]*Offer{},
			Votes: map[string]string{}}}
	if mode == "first_come" {
		d.Controller = &parties[0]
	}
	return d, nil
}

// spoken is how the reference names a move in its messages, for the events this chart splits by target.
func spoken(event string) string {
	for _, prefix := range []string{"ALL_SHARED", "DEADLINE"} {
		if strings.HasPrefix(event, prefix) {
			return strings.ToLower(prefix)
		}
	}
	if strings.HasPrefix(event, "CHANGE_TO_") {
		return "change_mode"
	}
	return strings.ToLower(event)
}

func move(d *state, event string) (*state, error) {
	to, ok := decision.Take(d.Phase, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Read the decision's phase with /v1/threads/show and act on that.",
			"a decision in %s cannot take %s", wirePhase(d.Phase), spoken(event))
	}
	c := d.clone()
	c.Phase = to
	return c, nil
}

func freshRound(d *state, f facts) {
	d.Proposal, d.Accepted, d.QuotaUsed, d.Rnd, d.Argued = nil, set{}, map[string]int{}, 0, set{}
	d.Suggestion, d.SuggestionState, d.Plan, d.Votes = nil, nil, nil, map[string]string{}
	d.Standing, d.DeadlineMS = setOf(f.parties...), f.freshDeadl
}

func everyoneAccepted(accepted set, parties []string) bool { return accepted.covers(parties) }

func suggestionAnswered(d *state) bool {
	return d.SuggestionState == nil || *d.SuggestionState != pending
}

func outcomeOf(decidedBy string, decider *string, o *Offer, provisional bool) *Outcome {
	out := &Outcome{DecidedBy: decidedBy, Decider: decider, Provisional: provisional, Plan: []any{}}
	if o != nil {
		out.Plan, out.Source = o.Plan, o.Message
	}
	return out
}

func agree(d *state, event string, o *Outcome, now int64) (*state, error) {
	c, err := move(d, event)
	if err != nil {
		return nil, err
	}
	c.Outcome, c.AgreedMS = o, &now
	return c, nil
}

func needsPlan(a act) ([]any, error) {
	if a.plan == nil {
		return nil, platform.Errorf("invalid_input", "Put the plan's steps in data, so the record holds exactly what was agreed (D12).",
			"$.data: %s carries a plan@1 value", a.name)
	}
	return a.plan, nil
}

func spend(d *state, actor string) (map[string]int, error) {
	used := d.QuotaUsed[actor]
	if used >= d.PerPartyMessages {
		return nil, platform.Errorf("invalid_state", "Accept, escalate, or wait for the deadline to hand the decision to the owners (D13).",
			"%s has used its %d counted messages", actor, d.PerPartyMessages)
	}
	out := map[string]int{}
	for k, v := range d.QuotaUsed {
		out[k] = v
	}
	out[actor] = used + 1
	return out, nil
}

func controllerOnly(d *state, a act) error {
	if d.Controller == nil || a.actor != *d.Controller {
		return platform.Errorf("act_not_allowed", "Suggest instead; the controller answers each suggestion before it decides.",
			"only the controller %s may %s in first come", str(d.Controller), a.name)
	}
	return nil
}

func str(s *string) string {
	if s == nil {
		return "None"
	}
	return *s
}

func shareContext(d *state, f facts, a act) (*state, error) {
	if !beforeResolving(d.Phase) {
		return nil, platform.Errorf("invalid_state", "Act in the decision's mode, or send more context with pastor_send.",
			"context exchange is over: the decision is %s", wirePhase(d.Phase))
	}
	if d.Ctx.has(a.actor) {
		return nil, platform.Errorf("invalid_state", "Send more context with pastor_send; the decision waits for the other parties.",
			"%s already shared its context", a.actor)
	}
	c := d.clone()
	c.Ctx = c.Ctx.with(a.actor)
	var err error
	if c.Phase == open {
		if c, err = move(c, "SHARE_CONTEXT"); err != nil {
			return nil, err
		}
	}
	if c.Ctx.covers(f.parties) {
		if c, err = move(c, "ALL_SHARED_"+strings.ToUpper(c.Mode)); err != nil {
			return nil, err
		}
		c.Standing = setOf(f.parties...)
	}
	return c, nil
}

func stated(d *state, a act) (*state, *Offer, error) {
	p, err := needsPlan(a)
	if err != nil {
		return nil, nil, err
	}
	o := &Offer{a.actor, &a.id, p}
	c := d.clone()
	c.Spoke, c.Latest = c.Spoke.with(a.actor), o
	c.Positions[a.actor] = o
	return c, o, nil
}

func putForward(d *state, f facts, a act) (*state, error) {
	if _, err := needsPlan(a); err != nil {
		return nil, err
	}
	if d.Proposal != nil && d.Proposal.By == a.actor {
		return nil, platform.Errorf("invalid_state", "Wait for the others to accept or counter, or withdraw it.",
			"%s's proposal is already on the table", a.actor)
	}
	quota, err := spend(d, a.actor)
	if err != nil {
		return nil, err
	}
	c, o, err := stated(d, a)
	if err != nil {
		return nil, err
	}
	c.Proposal, c.Accepted, c.QuotaUsed = o, setOf(a.actor), quota
	return c, nil
}

func acceptProposal(d *state, f facts, a act) (*state, error) {
	if a.hasData {
		return nil, platform.Errorf("invalid_input", "Send a counter with the changed plan instead.", "$.data: an accept carries no conditions (D12)")
	}
	if d.Proposal == nil {
		return nil, platform.Errorf("invalid_state", "Propose a plan first.", "no proposal is on the table")
	}
	if a.inReplyTo != nil && *a.inReplyTo != str(d.Proposal.Message) {
		return nil, platform.Errorf("invalid_state", fmt.Sprintf("Read the thread and accept %s, or counter it.", str(d.Proposal.Message)),
			"%s is no longer the proposal on the table", *a.inReplyTo)
	}
	if d.Accepted.has(a.actor) {
		return nil, platform.Errorf("invalid_state", "Wait for the other parties.", "%s already accepted this proposal", a.actor)
	}
	c := d.clone()
	c.Accepted = c.Accepted.with(a.actor)
	if everyoneAccepted(c.Accepted, f.parties) {
		return agree(c, "AGREE", outcomeOf("parties", nil, c.Proposal, false), f.now)
	}
	return c, nil
}

func withdraw(d *state, f facts, a act) (*state, error) {
	if d.Proposal == nil || d.Proposal.By != a.actor {
		return nil, platform.Errorf("invalid_state", "Only a proposal's author withdraws it.", "%s has no proposal on the table", a.actor)
	}
	c := d.clone()
	c.Proposal, c.Accepted = nil, set{}
	return c, nil
}

func escalate(d *state, f facts, a act) (*state, error) {
	c, err := move(d, "ESCALATE")
	if err != nil {
		return nil, err
	}
	c.EscalatedMS = &f.now
	return c, nil
}

func nextRound(c *state) {
	c.Argued, c.Rnd = set{}, c.Rnd+1
}

func argue(d *state, f facts, a act) (*state, error) {
	if _, err := needsPlan(a); err != nil {
		return nil, err
	}
	if !d.Standing.has(a.actor) {
		return nil, platform.Errorf("invalid_state", "Wait for the debate to end.", "%s conceded and no longer argues", a.actor)
	}
	if d.Argued.has(a.actor) {
		return nil, platform.Errorf("invalid_state", "Each standing party argues once per round; wait for the others.",
			"%s already argued this round", a.actor)
	}
	if d.Rnd >= d.Rounds {
		return nil, platform.Errorf("invalid_state", "Concede, or wait: the hub escalates the debate to the owners.",
			"all %d rounds are over", d.Rounds)
	}
	c, _, err := stated(d, a)
	if err != nil {
		return nil, err
	}
	c.Argued = c.Argued.with(a.actor)
	if c.Argued.covers(c.Standing.sorted()) {
		nextRound(c)
	}
	return c, nil
}

func concede(d *state, f facts, a act) (*state, error) {
	if !d.Standing.has(a.actor) {
		return nil, platform.Errorf("invalid_state", "Wait for the debate to end.", "%s already conceded", a.actor)
	}
	var unheard []string
	for _, p := range d.Standing.sorted() {
		if p != a.actor && !d.Spoke.has(p) {
			unheard = append(unheard, p)
		}
	}
	if len(unheard) > 0 {
		return nil, platform.Errorf("invalid_state", "A party concedes only after hearing every other standing position (D14).",
			"%s has not stated a position yet", strings.Join(unheard, ", "))
	}
	c := d.clone()
	c.Standing, c.Argued = c.Standing.without(a.actor), c.Argued.without(a.actor)
	if len(c.Standing) == 1 {
		winner := c.Standing.sorted()[0]
		return agree(c, "AGREE", outcomeOf("parties", &winner, c.Positions[winner], false), f.now)
	}
	if len(c.Standing) > 0 && c.Argued.covers(c.Standing.sorted()) {
		nextRound(c)
	}
	return c, nil
}

func suggest(d *state, f facts, a act) (*state, error) {
	if d.Controller != nil && a.actor == *d.Controller {
		return nil, platform.Errorf("act_not_allowed", "Decide, or adopt or reject the waiting suggestion.",
			"the controller decides and does not suggest")
	}
	if _, err := needsPlan(a); err != nil {
		return nil, err
	}
	if !suggestionAnswered(d) {
		return nil, platform.Errorf("invalid_state", "Wait until the controller adopts or rejects it.",
			"a suggestion is already waiting for the controller")
	}
	quota, err := spend(d, a.actor)
	if err != nil {
		return nil, err
	}
	c, o, err := stated(d, a)
	if err != nil {
		return nil, err
	}
	c.Suggestion, c.SuggestionState, c.QuotaUsed = o, ptr(pending), quota
	return c, nil
}

func answerSuggestion(d *state, f facts, a act) (*state, error) {
	if err := controllerOnly(d, a); err != nil {
		return nil, err
	}
	if suggestionAnswered(d) {
		return nil, platform.Errorf("invalid_state", "Decide, or wait for a suggestion.", "no suggestion is waiting")
	}
	c := d.clone()
	if a.name == "adopt" {
		c.SuggestionState, c.Plan, c.Latest = ptr(adopted), c.Suggestion, c.Suggestion
	} else {
		c.SuggestionState = ptr(rejected)
	}
	return c, nil
}

func controllerDecides(d *state, f facts, a act) (*state, error) {
	if err := controllerOnly(d, a); err != nil {
		return nil, err
	}
	if !suggestionAnswered(d) {
		return nil, platform.Errorf("invalid_state", "Adopt or reject it before deciding.", "a suggestion is waiting for an answer")
	}
	c := d.clone()
	if a.plan != nil {
		c.Plan = &Offer{a.actor, &a.id, a.plan}
	}
	return agree(c, "AGREE", outcomeOf("controller", c.Controller, c.Plan, false), f.now)
}

func checkSwitchable(d *state, f facts, mode string) error {
	if d.ModeChanges > 0 {
		return platform.Errorf("invalid_state", "A decision changes its mode once (D11).", "the mode already changed once")
	}
	if !slices.Contains(switchable, mode) || mode == d.Mode {
		return platform.Errorf("invalid_input", "Name another of "+strings.Join(switchable, ", ")+".",
			"$.data: cannot switch a %s decision to %s", d.Mode, mode)
	}
	return checkLimit(mode, f.parties)
}

func switchMode(d *state, f facts, mode, by string) (*state, error) {
	if err := checkSwitchable(d, f, mode); err != nil {
		return nil, err
	}
	c, err := move(d, "CHANGE_TO_"+strings.ToUpper(mode))
	if err != nil {
		return nil, err
	}
	freshRound(c, f)
	c.Mode, c.ModeSetBy, c.ModeChanges = mode, by, 1
	if c.Controller == nil {
		c.Controller = &f.parties[0]
	}
	return c, nil
}

func changeMode(d *state, f facts, a act) (*state, error) {
	if a.mode == "" {
		return nil, platform.Errorf("invalid_input", "Name one of "+strings.Join(switchable, ", ")+".",
			`$.data: change_mode names a mode, as {"mode": "debate"}`)
	}
	if err := checkSwitchable(d, f, a.mode); err != nil {
		return nil, err
	}
	c := d.clone()
	c.Votes[a.actor] = a.mode
	for _, p := range f.parties {
		if c.Votes[p] != a.mode {
			return c, nil
		}
	}
	return switchMode(d, f, a.mode, "parties")
}

var resolvingActs = map[string]func(*state, facts, act) (*state, error){
	"propose": putForward, "counter": putForward, "amend": putForward, "accept": acceptProposal, "withdraw": withdraw,
	"escalate": escalate, "argue": argue, "concede": concede, "suggest": suggest, "adopt": answerSuggestion,
	"reject": answerSuggestion, "decide": controllerDecides, "change_mode": changeMode,
}

// apply is one party's act on the decision.
func apply(d *state, f facts, a act) (*state, error) {
	if !slices.Contains(contract.ActsByMode[d.Mode], a.name) {
		return nil, platform.Errorf("act_not_allowed", fmt.Sprintf("In %s mode the acts are %s.", d.Mode, strings.Join(contract.ActsByMode[d.Mode], ", ")),
			"%s is not an act of %s mode", a.name, d.Mode)
	}
	if a.name == "share_context" {
		return shareContext(d, f, a)
	}
	if d.Phase != resolving(d.Mode) {
		return nil, platform.Errorf("invalid_state", "Share your context first, or read the decision's phase with /v1/threads/show.",
			"the decision is %s, not resolving", wirePhase(d.Phase))
	}
	return resolvingActs[a.name](d, f, a)
}

// resync keeps the decision in step with who the parties are now; it answers d itself when nothing changed.
func resync(d *state, f facts) (*state, error) {
	if beforeResolving(d.Phase) && !(d.Standing.covers(f.parties) && len(d.Standing) == len(f.parties)) {
		c := d.clone()
		c.Standing = setOf(f.parties...)
		return c, nil
	}
	if d.Phase == resolving(d.Mode) && !d.Ctx.covers(f.parties) {
		c, err := move(d, "PARTY_JOINS_WITH_CONSENT")
		if err != nil {
			return nil, err
		}
		freshRound(c, f)
		return c, nil
	}
	return d, nil
}

func reopen(d *state, f facts) (*state, error) {
	if d.Vetoes != 1 {
		return nil, platform.Errorf("invalid_state", "This decision closes as vetoed.", "an owner reopens a decision once, after its first veto")
	}
	c, err := move(d, "REOPEN")
	if err != nil {
		return nil, err
	}
	freshRound(c, f)
	c.Ctx, c.Outcome, c.AgreedMS, c.VetoedMS, c.Reopens = set{}, nil, nil, nil, c.Reopens+1
	return c, nil
}

func ownerMode(d *state, f facts, mode string) (*state, error) {
	if beforeResolving(d.Phase) {
		if d.ModeSetBy == "policy" {
			return nil, platform.Errorf("forbidden", "Policy outranks owners (D11).", "the space's policy set this decision's mode")
		}
		if !slices.Contains(modes, mode) {
			return nil, platform.Errorf("invalid_input", "Name one of "+strings.Join(modes, ", ")+".", "$.value: %s is not a mode", mode)
		}
		if d.ModeSetBy == "owners" && slices.Index(stricterFirst, d.Mode) < slices.Index(stricterFirst, mode) {
			mode = d.Mode
		}
		if err := checkLimit(mode, f.parties); err != nil {
			return nil, err
		}
		c := d.clone()
		c.Mode, c.ModeSetBy = mode, "owners"
		if c.Controller == nil && mode == "first_come" {
			c.Controller = &f.parties[0]
		}
		return c, nil
	}
	if d.Phase == resolving(d.Mode) {
		return switchMode(d, f, mode, "owners")
	}
	return nil, platform.Errorf("invalid_state", "Owners set the mode before or while the parties resolve.",
		"the mode of a %s decision cannot change", wirePhase(d.Phase))
}

func ownerChoice(d *state, f facts, owner, choice string, plan []any, mode string) (*state, error) {
	switch choice {
	case "decide":
		named := d.Latest
		if plan != nil {
			named = &Offer{owner, nil, plan}
		}
		return agree(d, "OWNERS_DECIDE", outcomeOf("owners", &owner, named, false), f.now)
	case "veto":
		c, err := move(d, "VETO")
		if err != nil {
			return nil, err
		}
		c.Vetoes, c.VetoedMS = c.Vetoes+1, &f.now
		return c, nil
	case "reopen":
		return reopen(d, f)
	}
	return ownerMode(d, f, mode)
}

// hubStep is the move the hub makes on its own, at a deadline, or nil when there is none.
func hubStep(d *state, f facts, vetoWindowMS, ownerSilenceMS int64) (*state, error) {
	switch {
	case beforeResolving(d.Phase) || d.Phase == resolving(d.Mode):
		if f.now >= d.DeadlineMS {
			if !f.present.covers(f.parties) {
				return move(d, "DEADLINE_ABSENT")
			}
			if d.Mode == "first_come" && d.Phase == resolving(d.Mode) && suggestionAnswered(d) {
				return agree(d, "DEADLINE_CONTROLLER", outcomeOf("controller", d.Controller, d.Plan, false), f.now)
			}
			c, err := move(d, "DEADLINE")
			if err == nil {
				c.EscalatedMS = &f.now
			}
			return c, err
		}
		if d.Phase == resolving("debate") && d.Rnd >= d.Rounds {
			c, err := move(d, "ESCALATE")
			if err == nil {
				c.EscalatedMS = &f.now
			}
			return c, err
		}
		if d.Phase == resolving("pareto") {
			c, err := move(d, "NO_LEADER")
			if err == nil {
				c.Mode = "peers"
			}
			return c, err
		}
	case d.Phase == escalated && f.now >= platform.Deref(d.EscalatedMS)+ownerSilenceMS:
		return agree(d, "OWNERS_SILENT_RULE", outcomeOf("rule", nil, d.Latest, true), f.now)
	case d.Phase == agreed && f.now >= platform.Deref(d.AgreedMS)+vetoWindowMS:
		c, err := move(d, "RECORD_WRITTEN")
		if err == nil {
			c.ClosedAs = ptr("record")
		}
		return c, err
	case d.Phase == vetoed && (d.Vetoes > 1 || f.now >= platform.Deref(d.VetoedMS)+ownerSilenceMS):
		c, err := move(d, "CLOSE")
		if err == nil {
			c.ClosedAs = ptr("vetoed")
		}
		return c, err
	}
	return nil, nil
}

// nextStep is the plan step an agent marks done: the one it names, or its first open one, in plan order.
func nextStep(plan []any, done []int64, actor string, step int64) (int64, error) {
	if step == 0 {
		for _, s := range plan {
			n := contract.Int(s.(map[string]any)["step"])
			if s.(map[string]any)["agent"] == actor && !slices.Contains(done, n) && (step == 0 || n < step) {
				step = n
			}
		}
		if step == 0 {
			return 0, platform.Errorf("invalid_state", "Read the record's plan.", "%s has no open step in this plan", actor)
		}
	}
	owner := ""
	for _, s := range plan {
		if n := contract.Int(s.(map[string]any)["step"]); n == step {
			owner, _ = s.(map[string]any)["agent"].(string)
			break
		}
	}
	if owner == "" {
		return 0, platform.Errorf("invalid_input", "Name a step of the record's plan.", "$.data: the plan has no step %d", step)
	}
	if owner != actor {
		return 0, platform.Errorf("forbidden", "Mark only your own steps done.", "step %d is %s's", step, owner)
	}
	if slices.Contains(done, step) {
		return 0, platform.Errorf("invalid_state", "Mark your next step done.", "step %d is already done", step)
	}
	var waiting []int64
	for _, s := range plan {
		if n := contract.Int(s.(map[string]any)["step"]); n < step && !slices.Contains(done, n) {
			waiting = append(waiting, n)
		}
	}
	if len(waiting) > 0 {
		slices.Sort(waiting)
		return 0, platform.Errorf("invalid_state", "Plan steps finish in order.", "step %d is not done yet", waiting[0])
	}
	return step, nil
}
