package watcher

import (
	"database/sql"
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

const (
	cardSchema = "pastor.handoff@1"
	maxHops    = 3
	offerCols  = "id, task, space, pause, paused_by, owner, agent, taker, state, give, why, record_seq, opens_ms, deadline_ms, woken_ms, ended, created_ms, updated_ms"
)

var (
	handoffChart = chart.Load("handoff")
	usageReasons = map[string]bool{"usage_limit": true, "rate_limit": true, "usage_low": true}
	windows      = map[string]string{"five_hour": "5-hour", "seven_day": "7-day"}
)

func offerMS() int64 { return platform.Seconds("PASTOR_HANDOFF_OFFER_S", 300) }

func sameAgentMS() int64 { return platform.Seconds("PASTOR_SAME_AGENT_S", 900) }

type offer struct {
	ID, Task, Space         string
	Pause                   int64
	PausedBy, Owner, Agent  string
	Taker, State, Give, Why string
	RecordSeq               int64
	OpensMS                 *int64
	DeadlineMS              int64
	WokenMS                 *int64
	Ended                   *string
	CreatedMS, UpdatedMS    int64
}

func scanOffer(row store.Scanner) (*offer, error) {
	o := &offer{}
	err := row.Scan(&o.ID, &o.Task, &o.Space, &o.Pause, &o.PausedBy, &o.Owner, &o.Agent, &o.Taker, &o.State, &o.Give,
		&o.Why, &o.RecordSeq, &o.OpensMS, &o.DeadlineMS, &o.WokenMS, &o.Ended, &o.CreatedMS, &o.UpdatedMS)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return o, err
}

func offerOf(tx *store.Tx, id string) (*offer, error) {
	return scanOffer(tx.QueryRow(`SELECT `+offerCols+` FROM handoffs WHERE id = ?`, id))
}

func openOf(tx *store.Tx, task string) (*offer, error) {
	return scanOffer(tx.QueryRow(`SELECT `+offerCols+` FROM handoffs WHERE task = ? AND state = ?`, task, handoffChart.Initial))
}

// view is the offer as handoff@1.
func (o *offer) view() map[string]any {
	return map[string]any{"handoff": o.ID, "task": o.Task, "repo": o.Space, "from": o.PausedBy, "owner": o.Owner,
		"agent": o.Agent, "state": o.State, "give": o.Give, "why": o.Why, "record_seq": o.RecordSeq,
		"opens_ms": o.OpensMS, "deadline_ms": o.DeadlineMS, "ended": o.Ended}
}

func (o *offer) event(tx *store.Tx, typ, actor string, data map[string]any) error {
	if data == nil {
		data = o.view()
	}
	_, err := events.Append(tx, o.Space, typ, actor, o.Task, data)
	platform.Log(typ, "handoff", o.ID, "task", o.Task, "agent", o.Agent, "state", o.State, "ended", o.Ended)
	return err
}

// move takes one handoff chart move; an offer that ends unclaimed takes its wake with it.
func (o *offer) move(tx *store.Tx, event, actor, why string, changes map[string]any) (*offer, error) {
	to, ok := handoffChart.Take(o.State, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Read the task with GET /v1/tasks/{id}; this offer is over.",
			"handoff %s is %s", o.ID, o.State)
	}
	if why == "" {
		why = strings.ToLower(event)
	}
	sets := map[string]any{"state": to, "updated_ms": platform.NowMS(), "ended": why}
	for k, v := range changes {
		sets[k] = v
	}
	after, err := scanOffer(tx.Update("handoffs", sets, `id = ? AND state = ? RETURNING `+offerCols, o.ID, o.State))
	if err != nil {
		return nil, err
	}
	if err := after.event(tx, "handoff."+to, actor, nil); err != nil {
		return nil, err
	}
	if to != "claimed" {
		return after, delivery.EndHandoff(tx, o.ID, false)
	}
	return after, nil
}

func when(ms *int64) string {
	if ms == nil || *ms == 0 {
		return "an unknown time"
	}
	return time.UnixMilli(*ms).UTC().Format("15:04") + " UTC"
}

// usageText says how much of its window the agent that paused had used, when it paused its own owner's task.
func usageText(tx *store.Tx, o *offer) (string, error) {
	owner := access.OwnerOf(o.PausedBy)
	if owner != o.Owner {
		return "", nil
	}
	harness := registry.NoHarness
	if access.IsAgentID(o.PausedBy) {
		card, err := registry.CardOf(tx, o.PausedBy)
		if err != nil {
			return "", err
		}
		if h, _ := card["harness"].(string); h != "" {
			harness = h
		}
	}
	var utilization sql.NullFloat64
	var window sql.NullString
	var resets sql.NullInt64
	err := tx.QueryRow(`SELECT utilization, window, resets_at_ms FROM usage_accounts WHERE owner = ? AND harness = ?`,
		owner, harness).Scan(&utilization, &window, &resets)
	if errors.Is(err, sql.ErrNoRows) || (err == nil && !utilization.Valid) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	name := windows[window.String]
	if name == "" {
		name = window.String
	}
	if name == "" {
		name = "usage"
	}
	var at *int64
	if resets.Valid {
		at = &resets.Int64
	}
	return fmt.Sprintf(" at %d%% of its %s window, resets %s", int64(math.RoundToEven(utilization.Float64*100)), name, when(at)), nil
}

// card is what the handoff card showed: the notice to the paused task's owner, and the offer with its reason,
// usage and moves.
func card(t *tasks.Task, o *offer, usage string) (string, map[string]any) {
	var wait string
	if o.OpensMS == nil {
		wait = "once its owner says yes"
	} else {
		s := int64(math.RoundToEven(float64(*o.OpensMS-o.CreatedMS) / 1000))
		switch {
		case s <= 0:
			wait = "now"
		case s < 120:
			wait = fmt.Sprintf("in %d s", s)
		default:
			wait = fmt.Sprintf("in %d minutes", int64(math.RoundToEven(float64(s)/60)))
		}
	}
	veto := " Veto to keep it."
	switch o.Give {
	case "auto":
		veto = ""
	case "ask":
		veto = " Allow it to hand it over."
	}
	line := fmt.Sprintf("%s paused (%s%s). Task %s is offered to %s %s.%s", o.PausedBy, platform.Deref(t.PausedReason), usage,
		o.Task, o.Agent, wait, veto)
	shown := o.view()
	shown["reason"], shown["hops"], shown["text"], shown["usage"] = t.PausedReason, t.Hops, line, nil
	if u := strings.TrimSpace(usage); u != "" {
		shown["usage"] = u
	}
	return line, shown
}

// place offers a paused task to taker: at once for the owner's own agents, otherwise as the owner's terms say.
func place(tx *store.Tx, t *tasks.Task, p Pause, taker *Taker, now int64) error {
	terms, err := network.TermsOf(tx, p.Origin)
	if err != nil {
		return err
	}
	give := terms.Give
	if taker.Owner == p.Origin {
		give = "auto"
	}
	var opens *int64
	switch give {
	case "auto":
		opens = &now
	case "window":
		at := now + terms.WindowS*1000
		opens = &at
	}
	deadline := platform.Deref(t.ParkDeadlineMS)
	if opens != nil {
		deadline = *opens + offerMS()
	}
	id := platform.NewID("h_")
	if _, err := tx.Exec(`INSERT INTO handoffs(`+offerCols+`) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		id, t.ID, t.Space, t.Epoch, platform.Deref(t.PausedBy), p.Origin, taker.Agent, taker.Owner, handoffChart.Initial, give,
		platform.Deref(t.PausedReason), t.RecordSeq, opens, deadline, nil, nil, now, now); err != nil {
		return err
	}
	o, err := offerOf(tx, id)
	if err != nil {
		return err
	}
	after, err := tasks.Move(tx, t, "OFFER", access.Hub, nil)
	if err != nil {
		return err
	}
	usage, err := usageText(tx, o)
	if err != nil {
		return err
	}
	line, shown := card(after, o, usage)
	if _, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{p.Origin}, Urgency: "normal",
		Text: line, Data: []map[string]any{{"schema": cardSchema, "value": o.view()}}}); err != nil {
		return err
	}
	if err := o.event(tx, "handoff.offered", access.Hub, shown); err != nil {
		return err
	}
	if opens != nil && *opens <= now {
		return wake(tx, o, now)
	}
	return nil
}

// wake queues the taker's handoff wake; a daemon takes it and claims the offer.
func wake(tx *store.Tx, o *offer, now int64) error {
	if _, err := delivery.QueueWake(tx, delivery.WakeRequest{Agent: o.Agent, Space: o.Space, Thread: o.Task,
		Reason: delivery.WakeHandoff, Task: o.Task, Handoff: o.ID, DeadlineMS: o.DeadlineMS}); err != nil {
		return err
	}
	if _, err := tx.Exec(`UPDATE handoffs SET woken_ms = ?, updated_ms = ? WHERE id = ?`, now, now, o.ID); err != nil {
		return err
	}
	platform.Log("handoff.woken", "handoff", o.ID, "task", o.Task, "agent", o.Agent)
	return nil
}

// tellOnce tells the paused task's owner something once per pause.
func tellOnce(tx *store.Tx, t *tasks.Task, p Pause, kind, text string) error {
	res, err := tx.Exec(`INSERT OR IGNORE INTO handoff_notices(task, pause, kind, owner, told_ms) VALUES (?, ?, ?, ?, ?)`,
		t.ID, t.Epoch, kind, p.Origin, p.Now)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return nil
	}
	if member, err := access.IsMember(tx, p.Origin); err != nil || !member {
		return err
	}
	if _, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{p.Origin}, Urgency: "normal",
		Text: text, Data: delivery.NoticeData(map[string]any{"notice": "handoff_" + kind, "task": t.ID})}); err != nil {
		return err
	}
	platform.Log("handoff."+kind, "task", t.ID, "owner", p.Origin)
	return nil
}

// nobody says why no agent may take the task, naming only the owner's own agents' reasons: a teammate's
// terms stay private.
func nobody(t *tasks.Task, p Pause, refused []judged) string {
	mineSet := map[string]bool{}
	othersRefused := 0
	for _, j := range refused {
		if j.taker.Owner == p.Origin {
			mineSet[j.why] = true
		} else {
			othersRefused++
		}
	}
	var mine []string
	for why := range mineSet {
		mine = append(mine, why)
	}
	sort.Strings(mine)
	var reasons []string
	if len(mine) > 0 {
		for i, why := range mine {
			mine[i] = strings.ReplaceAll(why, "_", " ")
		}
		reasons = append(reasons, "your other agents here cannot take it ("+strings.Join(mine, ", ")+")")
	}
	// With the owner's own agents in the repository, they are what the owner can act on: a teammate's usage
	// and the network's token sharing say nothing about a task that stays with its own person.
	if len(mine) == 0 {
		switch {
		case !p.SharingOn:
			reasons = append(reasons, "token sharing is off for the network (a member turns it on with pastor sharing on)")
		case p.Give == "never":
			reasons = append(reasons, "you set your tasks never to go to teammates")
		case othersRefused > 0 || len(refused) == 0:
			reasons = append(reasons, "no teammate's agent can take it now")
		}
	}
	back := ""
	if t.ResetsAtMS != nil {
		back = fmt.Sprintf(" Its usage resets at %s, and Pastor wakes %s then.", when(t.ResetsAtMS), platform.Deref(t.PausedBy))
	}
	return fmt.Sprintf("Nobody can take task %s now, so it stays paused for %s: %s.%s If nobody resumes it, it goes back "+
		"to ready for any agent to claim at %s.", t.ID, platform.Deref(t.PausedBy), strings.Join(reasons, "; "), back, when(t.ParkDeadlineMS))
}

func vetoed(tx *store.Tx, t *tasks.Task) (bool, error) {
	var one int
	err := tx.QueryRow(`SELECT 1 FROM handoffs WHERE task = ? AND pause = ? AND state = 'vetoed'`, t.ID, t.Epoch).Scan(&one)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	return err == nil, err
}

// waitsForItsAgent holds a usage pause for the agent that paused while its reset is near, and a while after.
func waitsForItsAgent(t *tasks.Task, now int64) bool {
	if !usageReasons[platform.Deref(t.PausedReason)] || t.ResetsAtMS == nil {
		return false
	}
	resets := *t.ResetsAtMS
	return resets-now <= sameAgentMS() && resets+sameAgentMS() > now
}

// step moves one paused or offered task along: an open offer advances, otherwise the best agent gets an
// offer, or the owner is told once why nobody can take it.
func step(tx *store.Tx, t *tasks.Task, now int64) error {
	o, err := openOf(tx, t.ID)
	if err != nil {
		return err
	}
	if o != nil {
		return advance(tx, t, o, now)
	}
	if t.State != "paused" || waitsForItsAgent(t, now) {
		return nil
	}
	if no, err := vetoed(tx, t); err != nil || no {
		return err
	}
	p, err := pauseOf(tx, t, now)
	if err != nil {
		return err
	}
	if t.Hops >= maxHops {
		return tellOnce(tx, t, p, "hops", fmt.Sprintf("Task %s has moved %d times, the most Pastor allows, so it stops "+
			"moving: it waits for %s, or goes back to ready for any agent to claim at %s.", t.ID, t.Hops, platform.Deref(t.PausedBy), when(t.ParkDeadlineMS)))
	}
	taker, refused, err := pick(tx, p)
	if err != nil {
		return err
	}
	if taker == nil {
		return tellOnce(tx, t, p, "nobody", nobody(t, p, refused))
	}
	return place(tx, t, p, taker, now)
}

// closeOffer ends an open offer and puts its task back to paused.
func closeOffer(tx *store.Tx, t *tasks.Task, o *offer, event, why, actor string) error {
	if _, err := o.move(tx, event, actor, why, nil); err != nil {
		return err
	}
	if t.State != "offered" {
		return nil
	}
	moved := "OFFER_EXPIRED"
	if event == "VETO" {
		moved = "VETO"
	}
	_, err := tasks.Move(tx, t, moved, actor, nil)
	return err
}

// advance expires an offer at its deadline, and once its veto window is over withdraws it from a taker that
// no longer fits or wakes the taker.
func advance(tx *store.Tx, t *tasks.Task, o *offer, now int64) error {
	if now >= o.DeadlineMS {
		return closeOffer(tx, t, o, "DEADLINE", "deadline", access.Hub)
	}
	if o.WokenMS != nil || o.OpensMS == nil || now < *o.OpensMS {
		return nil
	}
	why, err := still(tx, t, o, now, false)
	if err != nil {
		return err
	}
	if why != "" {
		return closeOffer(tx, t, o, "WITHDRAW", why, access.Hub)
	}
	platform.Log("handoff.window", "handoff", o.ID, "task", o.Task, "waited_ms", now-o.CreatedMS)
	return wake(tx, o, now)
}

// still re-checks the rules for the offered agent; "" when it may still take the task.
func still(tx *store.Tx, t *tasks.Task, o *offer, now int64, claiming bool) (string, error) {
	if t.Hops >= maxHops {
		return "hops", nil
	}
	p, err := pauseOf(tx, t, now)
	if err != nil {
		return "", err
	}
	found, err := takers(tx, p, o.ID, o.Agent)
	if err != nil || len(found) == 0 {
		return "not_registered", err
	}
	return Refusal(found[0], p, claiming), nil
}

// claim gives the offered task to the agent it was offered to, with a new claim. A refusal that changed
// something (the offer ended) comes back as refused, so the change commits.
func claim(tx *store.Tx, c *access.Caller, id string) (map[string]any, error, error) {
	o, err := offerOf(tx, id)
	if err != nil {
		return nil, nil, err
	}
	if o == nil || o.Agent != c.Agent {
		return nil, nil, platform.Errorf("not_found", "Claim the handoff id your wake named; only the offered agent may.",
			"no handoff %s offered to %s", id, c.Agent)
	}
	now := platform.NowMS()
	if o.State != handoffChart.Initial {
		return nil, platform.Errorf("claim_lost", "Start nothing: the task is not yours.", "handoff %s is %s (%s)",
			id, o.State, platform.Deref(o.Ended)), nil
	}
	t, err := tasks.Get(tx, o.Task)
	if err != nil {
		return nil, nil, err
	}
	if now >= o.DeadlineMS {
		if err := closeOffer(tx, t, o, "DEADLINE", "deadline", c.Agent); err != nil {
			return nil, nil, err
		}
		return nil, platform.Errorf("claim_lost", "Start nothing.", "handoff %s passed its deadline", id), nil
	}
	if o.OpensMS == nil || now < *o.OpensMS {
		return nil, platform.Errorf("invalid_state", "Claim it once the wake arrives.", "handoff %s waits for its owner until %s",
			id, when(o.OpensMS)), nil
	}
	why, err := still(tx, t, o, now, true)
	if err != nil {
		return nil, nil, err
	}
	if why != "" {
		if err := closeOffer(tx, t, o, "WITHDRAW", why, c.Agent); err != nil {
			return nil, nil, err
		}
		return nil, platform.Errorf("forbidden", "Start nothing; the watcher offers it to the next agent.",
			"%s may no longer take task %s: %s", c.Agent, t.ID, strings.ReplaceAll(why, "_", " ")), nil
	}
	lent := o.Taker != o.Owner
	if lent {
		if _, err := tx.Exec(`INSERT INTO takeovers(handoff, taker, agent, task, epoch, origin, claimed_ms) VALUES (?, ?, ?, ?, ?, ?, ?)`,
			id, o.Taker, c.Agent, t.ID, t.Epoch+1, o.Owner, now); err != nil {
			return nil, nil, err
		}
	}
	if _, err := o.move(tx, "CLAIM", c.Agent, "", nil); err != nil {
		return nil, nil, err
	}
	platform.Log("handoff.claimed", "handoff", id, "task", t.ID, "agent", c.Agent, "hops", t.Hops+1)
	if err := delivery.EndHandoff(tx, id, true); err != nil {
		return nil, nil, err
	}
	held, err := tasks.HandTo(tx, c, t)
	if err != nil {
		return nil, nil, err
	}
	if lent {
		if err := started(tx, c, t, o, now); err != nil {
			return nil, nil, err
		}
	}
	held["handoff"], held["record_seq"] = id, o.RecordSeq
	return held, nil, nil
}

// started tells the taker's person their agent works on a teammate's task on their usage, and the task's owner
// that the task moved; takeover.started carries what the takeover card showed, the taker's usage with it.
func started(tx *store.Tx, c *access.Caller, t *tasks.Task, o *offer, now int64) error {
	_, today, err := taken(tx, o.Taker, now)
	if err != nil {
		return err
	}
	terms, err := network.TermsOf(tx, o.Taker)
	if err != nil {
		return err
	}
	card, err := registry.CardOf(tx, c.Agent)
	if err != nil {
		return err
	}
	harness, _ := card["harness"].(string)
	usage, utilization, err := account(tx, o.Taker, harness, now)
	if err != nil {
		return err
	}
	if _, err := events.Append(tx, t.Space, "takeover.started", c.Agent, t.ID, map[string]any{"task": t.ID, "agent": c.Agent,
		"taker": o.Taker, "from": o.Owner, "today": today, "daily": terms.Daily, "usage": usage, "utilization": utilization,
		"reserve": terms.Reserve}); err != nil {
		return err
	}
	if _, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{o.Taker}, Urgency: "normal",
		Text: fmt.Sprintf("Your agent %s is working on %s's task %s on your usage (takeover %d of %d today). Stop it any "+
			"time: pastor takeover stop %s.", c.Agent, o.Owner, t.ID, today, terms.Daily, t.ID)}); err != nil {
		return err
	}
	_, err = delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{o.Owner}, Urgency: "normal",
		Text: fmt.Sprintf("Task %s moved to %s, on %s's usage: edits and pushes from %s on it are refused, and its edits "+
			"after the last snapshot come back as late work.", t.ID, c.Agent, o.Taker, o.PausedBy),
		Data: delivery.NoticeData(map[string]any{"notice": "handoff_moved", "task": t.ID})})
	return err
}

// owned is an open offer the caller's person may decide on: they own the paused task.
func owned(tx *store.Tx, c *access.Caller, id string) (*offer, error) {
	o, err := offerOf(tx, id)
	if err != nil {
		return nil, err
	}
	if o == nil {
		return nil, noHandoff(id)
	}
	if c.Owner != o.Owner {
		return nil, platform.Errorf("forbidden", "The owner of the paused task vetoes or allows its handoff.",
			"only %s decides handoff %s", o.Owner, id)
	}
	if o.State != handoffChart.Initial {
		return nil, platform.Errorf("invalid_state", "Read the task with GET /v1/tasks/{id}.", "handoff %s is %s (%s)",
			id, o.State, platform.Deref(o.Ended))
	}
	return o, nil
}

func noHandoff(id string) error {
	return platform.Errorf("not_found", "Use the id on the handoff card.", "no handoff %s", id)
}

func veto(tx *store.Tx, c *access.Caller, id, reason string) (map[string]any, error) {
	o, err := owned(tx, c, id)
	if err != nil {
		return nil, err
	}
	t, err := tasks.Get(tx, o.Task)
	if err != nil {
		return nil, err
	}
	if reason == "" {
		reason = "vetoed"
	}
	if err := closeOffer(tx, t, o, "VETO", reason, c.Owner); err != nil {
		return nil, err
	}
	after, err := offerOf(tx, id)
	if err != nil {
		return nil, err
	}
	return after.view(), nil
}

// approve opens an offer that waited for its owner's yes, and wakes the taker.
func approve(tx *store.Tx, c *access.Caller, id string) (map[string]any, error) {
	o, err := owned(tx, c, id)
	if err != nil {
		return nil, err
	}
	if o.OpensMS == nil {
		now := platform.NowMS()
		if _, err := tx.Exec(`UPDATE handoffs SET opens_ms = ?, deadline_ms = ?, updated_ms = ? WHERE id = ?`,
			now, now+offerMS(), now, id); err != nil {
			return nil, err
		}
		if o, err = offerOf(tx, id); err != nil {
			return nil, err
		}
		if err := wake(tx, o, now); err != nil {
			return nil, err
		}
		platform.Log("handoff.approved", "handoff", id, "owner", c.Owner)
	}
	after, err := offerOf(tx, id)
	if err != nil {
		return nil, err
	}
	return after.view(), nil
}

// handBack stops the caller's person's agent working on a task, which pauses it for the next agent but theirs.
func handBack(tx *store.Tx, c *access.Caller, id, reason string) (map[string]any, error) {
	t, err := tasks.Get(tx, id)
	if err != nil {
		return nil, err
	}
	if !t.Running() || access.OwnerOf(platform.Deref(t.Controller)) != c.Owner {
		return nil, platform.Errorf("forbidden", "Only the owner of the agent working on a task hands it back.",
			"%s runs no agent on task %s", c.Owner, id)
	}
	platform.Log("takeover.stop", "task", id, "by", c.Owner, "reason", reason)
	after, err := tasks.StopByHub(tx, t, "PAUSE", "handed_back")
	if err != nil {
		return nil, err
	}
	return after.View(), nil
}

// nextFor is the agent's oldest open offer it was woken for.
func nextFor(tx *store.Tx, agent string) (map[string]any, error) {
	o, err := scanOffer(tx.QueryRow(`SELECT `+offerCols+` FROM handoffs WHERE agent = ? AND state = ? AND woken_ms IS NOT NULL
		ORDER BY created_ms, id LIMIT 1`, agent, handoffChart.Initial))
	if err != nil || o == nil {
		return nil, err
	}
	return map[string]any{"handoff": o.ID, "task": o.Task, "record_seq": o.RecordSeq, "deadline_ms": o.DeadlineMS}, nil
}

// overReserve hands a takeover back at its next check-in once the taker's usage or terms no longer allow it.
func overReserve(tx *store.Tx, t *tasks.Task) (bool, error) {
	var taker string
	err := tx.QueryRow(`SELECT taker FROM takeovers WHERE task = ? AND agent = ? AND ended_ms IS NULL`, t.ID, platform.Deref(t.Controller)).Scan(&taker)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	terms, err := network.TermsOf(tx, taker)
	if err != nil {
		return false, err
	}
	card, err := registry.CardOf(tx, platform.Deref(t.Controller))
	if err != nil {
		return false, err
	}
	harness, _ := card["harness"].(string)
	usage, utilization, err := account(tx, taker, harness, platform.NowMS())
	if err != nil {
		return false, err
	}
	on, err := network.SharingOn(tx)
	return usage != "ok" || (utilization != nil && *utilization >= terms.Reserve) || terms.Take != "on" || !on, err
}

// follow closes the open offer of a task its own agent resumed, and ends the takeover of an agent that no
// longer controls its task.
func follow(tx *store.Tx, before, after *tasks.Task, event, actor string) error {
	if before.Stopped() && !after.Stopped() && event == "RESUME" {
		o, err := openOf(tx, after.ID)
		if err != nil {
			return err
		}
		if o != nil {
			if _, err := o.move(tx, "RESUME", actor, "resume", nil); err != nil {
				return err
			}
		}
	}
	if before.Controller == nil || platform.Deref(before.Controller) == platform.Deref(after.Controller) {
		return nil
	}
	ended := platform.Deref(after.PausedReason)
	if ended == "" {
		ended = strings.ToLower(event)
	}
	res, err := tx.Exec(`UPDATE takeovers SET ended_ms = ?, ended = ? WHERE task = ? AND agent = ? AND ended_ms IS NULL`,
		platform.NowMS(), ended, after.ID, *before.Controller)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return nil
	}
	_, err = events.Append(tx, after.Space, "takeover.ended", actor, after.ID,
		map[string]any{"task": after.ID, "agent": *before.Controller, "ended": ended})
	return err
}

// showOffer adds a task's open offer to what GET /v1/tasks/{id} shows.
func showOffer(tx *store.Tx, t *tasks.Task, shown map[string]any) error {
	o, err := openOf(tx, t.ID)
	if err != nil || o == nil {
		return err
	}
	shown["handoff"] = map[string]any{"id": o.ID, "agent": o.Agent, "opens_ms": o.OpensMS, "deadline_ms": o.DeadlineMS}
	return nil
}

// takeoversOf lists the takeovers a person's agents run now or started in the last day.
func takeoversOf(tx *store.Tx, login string, now int64) ([]map[string]any, error) {
	rows, err := tx.Query(`SELECT k.task, t.space, k.origin, k.agent, k.claimed_ms, k.ended_ms, k.ended FROM takeovers k
		JOIN tasks t ON t.id = k.task WHERE k.taker = ? AND (k.ended_ms IS NULL OR k.claimed_ms > ?) ORDER BY k.claimed_ms`,
		login, now-dayMS)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var task, space, origin, agent string
		var claimed int64
		var endedMS sql.NullInt64
		var ended sql.NullString
		if err := rows.Scan(&task, &space, &origin, &agent, &claimed, &endedMS, &ended); err != nil {
			return nil, err
		}
		state := "running"
		if endedMS.Valid {
			state = ended.String
		}
		out = append(out, map[string]any{"task": task, "repo": space, "from": origin, "agent": agent, "state": state,
			"started_ms": claimed})
	}
	return out, rows.Err()
}
