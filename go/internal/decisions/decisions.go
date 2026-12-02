// Package decisions is the hub component for decisions: how the parties of a thread settle a question, in peers,
// debate, first come or pareto mode, and how their owners decide, veto or reopen it.
package decisions

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	columns     = "id, thread, question, mode, mode_set_by, controller, phase, per_party_messages, rounds, deadline_ms, quota_used, standing, vetoes, mode_changes, escalated_ms, state"
	inSpace     = "thread IN (SELECT id FROM threads WHERE space = ?)"
	slowReplies = 10
)

var (
	decisionActs = func() map[string]bool {
		out := map[string]bool{"step_done": true}
		for a := range contract.Acts {
			out[a] = true
		}
		return out
	}()
	choices     = []string{"decide", "veto", "reopen", "mode"}
	phaseEvents = map[string]string{escalated: "decision.escalated", vetoed: "decision.vetoed", timedOut: "decision.timed_out"}
	agreedBy    = map[string]string{"owners": "%s decided for the owners",
		"rule":       "the owners were silent, so the policy rule decided, provisionally",
		"controller": "the deadline passed with nothing pending, so the controller's plan stands"}
)

type policy struct {
	perPartyMessages, rounds                 int
	deadlineMS, vetoWindowMS, ownerSilenceMS int64
}

func readPolicy() policy {
	return policy{perPartyMessages: platform.Count("PASTOR_DECISION_QUOTA", 3), rounds: platform.Count("PASTOR_DEBATE_ROUNDS", 2),
		deadlineMS: platform.Seconds("PASTOR_DECISION_DEADLINE_S", 600), vetoWindowMS: platform.Seconds("PASTOR_VETO_WINDOW_S", 10),
		ownerSilenceMS: platform.Seconds("PASTOR_OWNER_SILENCE_S", 1800)}
}

// OnEvent sees each decision event in the transaction that appends it, and an error undoes the change; the
// reports layer adds to it in its init.
var OnEvent []func(tx *store.Tx, e events.Event) error

func init() { delivery.DecisionOf = decisionOf }

// decisionOf is a thread's current decision as decision@1, and that decision's record.
func decisionOf(tx *store.Tx, thread, space string) (map[string]any, map[string]any, error) {
	d, err := current(tx, thread, space, false)
	if d == nil || err != nil {
		return nil, nil, err
	}
	ps, err := parties(tx, thread)
	if err != nil {
		return nil, nil, err
	}
	record, err := recordOf(tx, d.ID)
	return wire(d, ps), record, err
}

func noDecision(id string) error {
	return platform.Errorf("not_found", "Use a decision id from decision.opened.", "no decision %s", id)
}

func scan(row store.Scanner) (*state, error) {
	d := &state{}
	var quota, standing, extraJSON string
	if err := row.Scan(&d.ID, &d.Thread, &d.Question, &d.Mode, &d.ModeSetBy, &d.Controller, &d.Phase, &d.PerPartyMessages,
		&d.Rounds, &d.DeadlineMS, &quota, &standing, &d.Vetoes, &d.ModeChanges, &d.EscalatedMS, &extraJSON); err != nil {
		return nil, err
	}
	json.Unmarshal([]byte(quota), &d.QuotaUsed)
	json.Unmarshal([]byte(standing), &d.Standing)
	json.Unmarshal([]byte(extraJSON), &d.extra)
	for _, s := range []*set{&d.Ctx, &d.Accepted, &d.Argued, &d.Spoke} {
		if *s == nil {
			*s = set{}
		}
	}
	if d.Positions == nil {
		d.Positions = map[string]*Offer{}
	}
	if d.Votes == nil {
		d.Votes = map[string]string{}
	}
	return d, nil
}

func get(tx *store.Tx, id, space string) (*state, error) {
	d, err := scan(tx.QueryRow(`SELECT `+columns+` FROM decisions WHERE id = ? AND `+inSpace, id, space))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, noDecision(id)
	}
	return d, err
}

func current(tx *store.Tx, thread, space string, recorded bool) (*state, error) {
	q := `SELECT ` + columns + ` FROM decisions d WHERE thread = ? AND ` + inSpace
	if recorded {
		q += ` AND EXISTS (SELECT 1 FROM decision_records r WHERE r.decision = d.id)`
	}
	d, err := scan(tx.QueryRow(q+` ORDER BY opened_ms DESC, rowid DESC LIMIT 1`, thread, space))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return d, err
}

func SpaceOf(tx *store.Tx, id string) (string, error) {
	var space string
	err := tx.QueryRow(`SELECT t.space FROM decisions d JOIN threads t ON t.id = d.thread WHERE d.id = ?`, id).Scan(&space)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	return space, err
}

func parties(tx *store.Tx, thread string) ([]string, error) {
	in, err := delivery.Participants(tx, thread)
	if err != nil {
		return nil, err
	}
	out := []string{}
	for _, p := range in {
		if p.Role == "party" {
			out = append(out, p.Agent)
		}
	}
	return out, nil
}

func deadline(tx *store.Tx, parties []string, now int64, p policy) (int64, error) {
	var slowest int64
	for _, a := range parties {
		card, err := registry.CardOf(tx, a)
		if err != nil {
			return 0, err
		}
		slowest = max(slowest, registry.TypicalReplyMS(card))
	}
	return now + max(p.deadlineMS, slowReplies*slowest), nil
}

func factsOf(tx *store.Tx, d *state, p policy) (facts, error) {
	ps, err := parties(tx, d.Thread)
	if err != nil {
		return facts{}, err
	}
	present := set{}
	for _, a := range ps {
		state, err := registry.PresenceOf(tx, a)
		if err != nil {
			return facts{}, err
		}
		if state != registry.Offline {
			present[a] = true
		}
	}
	now := platform.NowMS()
	fresh, err := deadline(tx, ps, now, p)
	return facts{ps, present, now, fresh}, err
}

// wire is the decision as decision@1.
func wire(d *state, parties []string) map[string]any {
	standing := []string{}
	for _, p := range parties {
		if d.Standing.has(p) {
			standing = append(standing, p)
		}
	}
	quota := map[string]any{}
	for k, v := range d.QuotaUsed {
		quota[k] = v
	}
	return map[string]any{"id": d.ID, "thread": d.Thread, "question": d.Question, "mode": d.Mode, "mode_set_by": d.ModeSetBy,
		"controller": d.Controller, "phase": wirePhase(d.Phase),
		"budget":     map[string]any{"per_party_messages": d.PerPartyMessages, "deadline_ms": d.DeadlineMS, "rounds": d.Rounds},
		"quota_used": quota, "standing": standing, "vetoes": d.Vetoes, "mode_changes": d.ModeChanges}
}

func with(data, more map[string]any) map[string]any {
	out := maps.Clone(data)
	maps.Copy(out, more)
	return out
}

func appendEvent(tx *store.Tx, d *state, kind, actor string, data any) error {
	e, err := events.Append(tx, d.Space, kind, actor, d.Thread, data)
	if err != nil {
		return err
	}
	for _, f := range OnEvent {
		if err := f(tx, e); err != nil {
			return err
		}
	}
	return nil
}

type actTaken struct {
	a        act
	envelope json.RawMessage
	data     any
}

func save(tx *store.Tx, d *state, now int64) error {
	quota, _ := json.Marshal(d.QuotaUsed)
	standing, _ := json.Marshal(d.Standing)
	extraJSON, _ := json.Marshal(d.extra)
	_, err := tx.Exec(`UPDATE decisions SET mode = ?, mode_set_by = ?, controller = ?, phase = ?, deadline_ms = ?, quota_used = ?,
		standing = ?, vetoes = ?, mode_changes = ?, escalated_ms = ?, state = ?, updated_ms = ? WHERE id = ?`,
		d.Mode, d.ModeSetBy, d.Controller, d.Phase, d.DeadlineMS, string(quota), string(standing), d.Vetoes, d.ModeChanges,
		d.EscalatedMS, string(extraJSON), now, d.ID)
	return err
}

// commit stores a move and streams what it changed.
func commit(tx *store.Tx, before, after *state, f facts, actor string, taken *actTaken, choice string) error {
	if err := save(tx, after, f.now); err != nil {
		return err
	}
	data := wire(after, f.parties)
	if taken != nil {
		if _, err := tx.Exec(`INSERT INTO decision_acts(id, decision, actor, act, body, at_ms) VALUES (?, ?, ?, ?, ?, ?)`,
			taken.a.id, after.ID, taken.a.actor, taken.a.name, string(taken.envelope), f.now); err != nil {
			return err
		}
		more := map[string]any{"act": taken.a.name, "message": taken.a.id, "text": taken.a.text}
		if taken.data != nil {
			more["data"] = taken.data
		}
		if err := appendEvent(tx, after, "decision.act", taken.a.actor, with(data, more)); err != nil {
			return err
		}
	}
	if choice != "" {
		if err := appendEvent(tx, after, "owner.decision", actor, map[string]any{"decision": after.ID, "owner": actor, "choice": choice}); err != nil {
			return err
		}
	}
	if after.Mode != before.Mode {
		if err := appendEvent(tx, after, "decision.mode_changed", actor, data); err != nil {
			return err
		}
	}
	switch {
	case after.Phase == before.Phase:
		return nil
	case after.Phase == context && before.Phase != open:
		return appendEvent(tx, after, "decision.reopened", actor, data)
	case phaseEvents[after.Phase] != "":
		return appendEvent(tx, after, phaseEvents[after.Phase], actor, data)
	case after.Phase == agreed && taken == nil:
		text := agreedBy[after.Outcome.DecidedBy]
		if after.Outcome.DecidedBy == "owners" {
			text = fmt.Sprintf(text, str(after.Outcome.Decider))
		}
		return appendEvent(tx, after, "decision.act", actor, with(data, map[string]any{"act": "decide", "message": nil, "text": text}))
	case after.Phase == closed:
		if after.ClosedAs != nil && *after.ClosedAs == "record" {
			if err := writeRecord(tx, after, f.now, actor); err != nil {
				return err
			}
		}
		return appendEvent(tx, after, "decision.closed", actor, data)
	}
	return nil
}

func writeRecord(tx *store.Tx, d *state, now int64, actor string) error {
	o := d.Outcome
	record := map[string]any{"id": platform.NewID("r_"), "decision": d.ID, "decided_by": o.DecidedBy, "provisional": o.Provisional,
		"at_ms": now, "plan": o.Plan, "steps_done": []int64{}}
	plan, _ := json.Marshal(o.Plan)
	provisional := 0
	if o.Provisional {
		provisional = 1
	}
	if _, err := tx.Exec(`INSERT INTO decision_records(id, decision, decided_by, provisional, plan, steps_done, at_ms)
		VALUES (?, ?, ?, ?, ?, '[]', ?)`, record["id"], d.ID, o.DecidedBy, provisional, string(plan), now); err != nil {
		return err
	}
	return appendEvent(tx, d, "decision.made", actor, record)
}

func synced(tx *store.Tx, d *state, f facts) (*state, error) {
	after, err := resync(d, f)
	if err != nil || after == d {
		return d, err
	}
	return after, commit(tx, d, after, f, access.Hub, nil, "")
}

// openDecision opens a thread's decision; one at a time per thread.
func openDecision(tx *store.Tx, thread, space, question, mode, modeSetBy string) (map[string]any, error) {
	view, err := delivery.ThreadView(tx, thread, space)
	if err != nil {
		return nil, err
	}
	if was, err := current(tx, thread, space, false); err != nil {
		return nil, err
	} else if was != nil && !decision.IsFinal(was.Phase) {
		return nil, platform.Errorf("invalid_state", "Act in that decision, or open the new one after it ends.",
			"%s already has the decision %s in progress", thread, was.ID)
	}
	ps := []string{}
	for _, p := range view.Participants {
		if p.Role == "party" {
			ps = append(ps, p.Agent)
		}
	}
	p := readPolicy()
	now := platform.NowMS()
	due, err := deadline(tx, ps, now, p)
	if err != nil {
		return nil, err
	}
	d, err := opened(platform.NewID("d_"), thread, space, question, mode, modeSetBy, ps, p.perPartyMessages, p.rounds, due)
	if err != nil {
		return nil, err
	}
	extraJSON, _ := json.Marshal(d.extra)
	standing, _ := json.Marshal(d.Standing)
	if _, err := tx.Exec(`INSERT INTO decisions(`+columns+`, opened_ms, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, 0, 0, NULL, ?, ?, ?)`,
		d.ID, d.Thread, d.Question, d.Mode, d.ModeSetBy, d.Controller, d.Phase, d.PerPartyMessages, d.Rounds, d.DeadlineMS,
		string(standing), string(extraJSON), now, now); err != nil {
		return nil, err
	}
	data := wire(d, ps)
	return data, appendEvent(tx, d, "decision.opened", access.Hub, data)
}

// openThread opens a thread and, unless it is a chat, its decision, in one transaction.
func openThread(ctx *hub.Ctx) (any, error) {
	var body struct {
		App   string   `json:"app"`
		Topic string   `json:"topic"`
		ID    string   `json:"id"`
		With  []string `json:"with"`
		Mode  *string  `json:"mode"`
	}
	ctx.Decode(&body)
	if body.App == "chat" && body.Mode != nil {
		return nil, platform.Errorf("invalid_input", "Leave out mode, or use app discuss.", "$.mode: a chat thread has no decision")
	}
	mode, setBy := "peers", "default"
	if body.Mode != nil {
		mode, setBy = *body.Mode, "parties"
		if ctx.Caller.Role == "owner" {
			setBy = "owners"
		}
	}
	return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
		t, err := delivery.OpenWith(tx, ctx.Caller, ctx.Repo, body.App, body.Topic, body.With, body.ID)
		if err != nil || body.App == "chat" {
			return map[string]any{"thread": t, "decision": nil}, err
		}
		d, err := openDecision(tx, t.ID, ctx.Repo, body.Topic, mode, setBy)
		if err != nil {
			return nil, err
		}
		id, _ := d["id"].(string)
		t.Decision = &id
		return map[string]any{"thread": t, "decision": d}, nil
	})
}

// planFrom reads a plan@1 value; where names it in an error.
func planFrom(value map[string]any, where string) ([]any, error) {
	if _, ok := value["steps"]; !ok {
		return nil, nil
	}
	if err := contract.Check("plan@1", value); err != nil {
		pe := err.(*platform.Error)
		return nil, platform.Errorf("invalid_input", pe.Hint, "%s%s", where, pe.Message[1:])
	}
	return value["steps"].([]any), nil
}

// parseAct reads a decision act from an envelope decoded with exact numbers.
func parseAct(c *access.Caller, e map[string]any) (act, string, error) {
	from, _ := e["from"].(string)
	if from != c.Agent {
		return act{}, "", platform.Errorf("forbidden", "Set from to your own agent id.", "%s cannot act as %s", c.Agent, from)
	}
	thread, _ := e["thread"].(string)
	if thread == "" {
		return act{}, "", platform.Errorf("invalid_input", "Use the thread id of the decision.", "$.thread: a decision act names its thread")
	}
	name, _ := e["act"].(string)
	if !decisionActs[name] {
		return act{}, "", platform.Errorf("act_not_allowed", "Send say, ask and answer with /v1/send.", "%s is not a decision act", name)
	}
	a := act{id: e["id"].(string), actor: c.Agent, name: name, text: e["text"].(string)}
	if r, ok := e["in_reply_to"].(string); ok {
		a.inReplyTo = &r
	}
	data, _ := e["data"].([]any)
	a.hasData = len(data) > 0
	for i, item := range data {
		value := item.(map[string]any)["value"].(map[string]any)
		where := fmt.Sprintf("$.data[%d].value", i)
		if a.plan == nil {
			p, err := planFrom(value, where)
			if err != nil {
				return act{}, "", err
			}
			a.plan = p
		}
		if m, ok := value["mode"].(string); ok {
			a.mode = m
		}
		_, steps := value["steps"]
		if s, has := value["step"]; has && !steps {
			n, ok := s.(json.Number)
			step, err := n.Int64()
			if !ok || err != nil || step < 1 {
				return act{}, "", platform.Errorf("invalid_input", "Name the step you finished.", "%s.step: a plan step number from 1", where)
			}
			a.step = step
		}
	}
	return a, thread, nil
}

func party(tx *store.Tx, c *access.Caller, d *state, thread string) (*state, error) {
	if d == nil {
		return nil, platform.Errorf("not_found", "Open one with /v1/threads/open, or read the thread with /v1/threads/show.",
			"no decision on thread %s", thread)
	}
	in, err := delivery.Participants(tx, thread)
	if err != nil {
		return nil, err
	}
	role := ""
	for _, p := range in {
		if p.Agent == c.Agent {
			role = p.Role
		}
	}
	if role != "party" {
		what := "not a participant"
		if role != "" {
			what = "an observer"
		}
		return nil, platform.Errorf("forbidden", "Only the thread's parties act in its decision; observers never decide.",
			"%s is %s of %s", c.Agent, what, thread)
	}
	return d, nil
}

// seen is the decision an act id was already taken in, or "" for a new act.
func seen(tx *store.Tx, c *access.Caller, id string) (string, error) {
	var decision, space, sender string
	err := tx.QueryRow(`SELECT a.decision, t.space, a.actor FROM decision_acts a JOIN decisions d ON d.id = a.decision
		JOIN threads t ON t.id = d.thread WHERE a.id = ?`, id).Scan(&decision, &space, &sender)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	if space != c.Space || sender != c.Agent {
		return "", platform.Errorf("invalid_state", "Send with a new id.", "act id %s is taken", id)
	}
	return decision, nil
}

// send posts the act to the whole thread, as a message.
func send(tx *store.Tx, c *access.Caller, raw []byte, thread string) error {
	var e delivery.Envelope
	if err := json.Unmarshal(raw, &e); err != nil {
		return err
	}
	e.Thread, e.To = &thread, []delivery.Address{{Kind: "thread", ID: thread}}
	_, err := delivery.Send(tx, c, &e)
	return err
}

// decide is one party's act in the thread's current decision.
func decide(tx *store.Tx, c *access.Caller, raw []byte) (map[string]any, error) {
	decoded, err := contract.Decode(raw)
	if err != nil {
		return nil, err
	}
	envelope := decoded.(map[string]any)
	a, thread, err := parseAct(c, envelope)
	if err != nil {
		return nil, err
	}
	if a.name == "step_done" {
		return stepDone(tx, c, raw, a, thread)
	}
	d, err := current(tx, thread, c.Space, false)
	if err != nil {
		return nil, err
	}
	if d, err = party(tx, c, d, thread); err != nil {
		return nil, err
	}
	if was, err := seen(tx, c, a.id); err != nil {
		return nil, err
	} else if was != "" {
		if d, err = get(tx, was, c.Space); err != nil {
			return nil, err
		}
		ps, err := parties(tx, d.Thread)
		return wire(d, ps), err
	}
	p := readPolicy()
	f, err := factsOf(tx, d, p)
	if err != nil {
		return nil, err
	}
	if d, err = synced(tx, d, f); err != nil {
		return nil, err
	}
	after, err := apply(d, f, a)
	if err != nil {
		return nil, err
	}
	if err := commit(tx, d, after, f, a.actor, &actTaken{a, raw, envelope["data"]}, ""); err != nil {
		return nil, err
	}
	return wire(after, f.parties), send(tx, c, raw, thread)
}

func recordOf(tx *store.Tx, decision string) (map[string]any, error) {
	var id, decidedBy, plan, done string
	var provisional, at int64
	err := tx.QueryRow(`SELECT id, decided_by, provisional, plan, steps_done, at_ms FROM decision_records WHERE decision = ?`, decision).
		Scan(&id, &decidedBy, &provisional, &plan, &done, &at)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var steps []any
	var stepsDone []int64
	json.Unmarshal([]byte(plan), &steps)
	json.Unmarshal([]byte(done), &stepsDone)
	return map[string]any{"id": id, "decision": decision, "decided_by": decidedBy, "provisional": provisional == 1, "at_ms": at,
		"plan": steps, "steps_done": stepsDone}, nil
}

func stepDone(tx *store.Tx, c *access.Caller, raw []byte, a act, thread string) (map[string]any, error) {
	d, err := current(tx, thread, c.Space, true)
	if err != nil {
		return nil, err
	}
	if d, err = party(tx, c, d, thread); err != nil {
		return nil, err
	}
	was, err := seen(tx, c, a.id)
	if err != nil {
		return nil, err
	}
	if was == "" {
		record, err := recordOf(tx, d.ID)
		if err != nil {
			return nil, err
		}
		done := record["steps_done"].([]int64)
		step, err := nextStep(record["plan"].([]any), done, a.actor, a.step)
		if err != nil {
			return nil, err
		}
		done = append(done, step)
		sort.Slice(done, func(i, j int) bool { return done[i] < done[j] })
		record["steps_done"] = done
		listed, _ := json.Marshal(done)
		if _, err := tx.Exec(`UPDATE decision_records SET steps_done = ? WHERE id = ?`, string(listed), record["id"]); err != nil {
			return nil, err
		}
		if _, err := tx.Exec(`INSERT INTO decision_acts(id, decision, actor, act, body, at_ms) VALUES (?, ?, ?, ?, ?, ?)`,
			a.id, d.ID, a.actor, a.name, string(raw), platform.NowMS()); err != nil {
			return nil, err
		}
		if err := appendEvent(tx, d, "decision.step_done", a.actor, record); err != nil {
			return nil, err
		}
		if err := send(tx, c, raw, thread); err != nil {
			return nil, err
		}
	}
	ps, err := parties(tx, thread)
	return wire(d, ps), err
}

func ownerValue(choice string, value any) ([]any, string, error) {
	switch choice {
	case "decide":
		if value == nil {
			return nil, "", nil
		}
		var plan []any
		if m, ok := value.(map[string]any); ok {
			var err error
			if plan, err = planFrom(m, "$.value"); err != nil {
				return nil, "", err
			}
		}
		if plan == nil {
			return nil, "", platform.Errorf("invalid_input", `Send {"steps": [{"step": 1, "agent": ..., "does": ...}]}.`,
				"$.value: decide takes a plan@1 value, or none for the latest plan")
		}
		return plan, "", nil
	case "mode":
		mode, ok := value.(string)
		if !ok {
			return nil, "", platform.Errorf("invalid_input", "Send one of "+strings.Join(modes, ", ")+".", "$.value: mode takes the mode's name")
		}
		return nil, mode, nil
	}
	return nil, "", nil
}

// OwnerChoice is an owner of one of the parties deciding, vetoing, reopening or setting the mode.
func OwnerChoice(tx *store.Tx, owner, id, space, choice string, value any) (map[string]any, error) {
	if !slices.Contains(choices, choice) {
		return nil, platform.Errorf("invalid_input", "A decision takes "+strings.Join(choices, ", ")+".", "$.choice: %s is not a decision choice", choice)
	}
	d, err := get(tx, id, space)
	if err != nil {
		return nil, err
	}
	p := readPolicy()
	f, err := factsOf(tx, d, p)
	if err != nil {
		return nil, err
	}
	theirs := false
	for _, a := range f.parties {
		theirs = theirs || access.OwnerOf(a) == owner
	}
	if !theirs {
		return nil, platform.Errorf("forbidden", "Only an owner of one of the parties decides for them.",
			"%s has no agent among the parties of %s", owner, id)
	}
	plan, mode, err := ownerValue(choice, value)
	if err != nil {
		return nil, err
	}
	if d, err = synced(tx, d, f); err != nil {
		return nil, err
	}
	after, err := ownerChoice(d, f, owner, choice, plan, mode)
	if err != nil {
		return nil, err
	}
	return wire(after, f.parties), commit(tx, d, after, f, owner, nil, choice)
}

// join adds an agent to a decision's thread; a party joining a decision being resolved restarts its round.
func join(tx *store.Tx, thread, space, agent, role string, consenting []string) (*delivery.Thread, error) {
	d, err := current(tx, thread, space, false)
	if err != nil {
		return nil, err
	}
	live := d != nil && !decision.IsFinal(d.Phase)
	ps, err := parties(tx, thread)
	if err != nil {
		return nil, err
	}
	if live && role == "party" && !slices.Contains(ps, agent) {
		if err := checkLimit(d.Mode, append(slices.Clone(ps), agent)); err != nil {
			return nil, err
		}
	}
	joined, err := delivery.Join(tx, thread, space, agent, role, consenting)
	if err != nil || !live {
		return joined, err
	}
	p := readPolicy()
	f, err := factsOf(tx, d, p)
	if err != nil {
		return nil, err
	}
	_, err = synced(tx, d, f)
	return joined, err
}

func settle(tx *store.Tx, d *state, p policy) error {
	f, err := factsOf(tx, d, p)
	if err != nil {
		return err
	}
	if d, err = synced(tx, d, f); err != nil {
		return err
	}
	for {
		after, err := hubStep(d, f, p.vetoWindowMS, p.ownerSilenceMS)
		if err != nil || after == nil {
			return err
		}
		if err := commit(tx, d, after, f, access.Hub, nil, ""); err != nil {
			return err
		}
		d = after
	}
}

// tick moves every open decision whose deadline, veto window or owners' silence ran out, or whose parties
// changed, each in its own write; one read finds them, so an idle decision costs no write.
func tick(db *store.DB) error {
	p := readPolicy()
	var moving []*state
	if err := db.Read(func(tx *store.Tx) error {
		open, err := store.Rows(tx, scan, `SELECT `+columns+` FROM decisions WHERE phase NOT IN ('closed', 'timed_out')
			ORDER BY opened_ms, id`)
		if err != nil {
			return err
		}
		for _, d := range open {
			f, err := factsOf(tx, d, p)
			if err != nil {
				return err
			}
			if hubMoves(d, f, p) {
				moving = append(moving, d)
			}
		}
		return nil
	}); err != nil {
		return err
	}
	for _, o := range moving {
		if err := db.Write(func(tx *store.Tx) error {
			d, err := get(tx, o.ID, o.Space)
			if err != nil {
				return err
			}
			return settle(tx, d, p)
		}); err != nil {
			return err
		}
	}
	return nil
}

// hubMoves says whether settle would change d: the parties moved, or the hub has a step of its own. A
// refused move counts, so settle reports it.
func hubMoves(d *state, f facts, p policy) bool {
	if synced, err := resync(d, f); err != nil || synced != d {
		return true
	}
	after, err := hubStep(d, f, p.vetoWindowMS, p.ownerSilenceMS)
	return after != nil || err != nil
}

func Register(h *hub.Hub) {
	h.Add("decisions",
		hub.Route{Method: "POST", Path: "/v1/threads/open", Roles: []string{"agent", "owner"}, Scope: delivery.Opening,
			Schema: "thread_open@1", Handle: openThread},
		hub.Route{Method: "POST", Path: "/v1/decide", Roles: []string{"agent", "hosted"}, Scope: hub.Own, Schema: "envelope@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return decide(tx, ctx.Caller, ctx.Body) })
			}},
		hub.Route{Method: "POST", Path: "/v1/owner", Roles: []string{"owner"}, Scope: hub.ByRow(`SELECT t.space FROM decisions d JOIN threads t ON t.id = d.thread WHERE d.id = ?`,
			hub.Field("decision"), noDecision), Schema: "owner_action@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				decoded, err := contract.Decode(ctx.Body)
				if err != nil {
					return nil, err
				}
				b := decoded.(map[string]any)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return OwnerChoice(tx, ctx.Caller.Owner, b["decision"].(string), ctx.Repo, b["choice"].(string), b["value"])
				})
			}},
	)
	h.AddTick(hub.Tick{Name: "decisions.settle", Run: tick})
}
