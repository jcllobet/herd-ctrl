package watcher

import (
	"cmp"
	"database/sql"
	"encoding/json"
	"errors"
	"slices"
	"sort"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

const (
	all    = "all"
	own    = "own"
	others = "others"
	dayMS  = 24 * 60 * 60 * 1000
)

// Taker is an agent that might take a paused task, with everything the rules look at.
type Taker struct {
	Agent, Owner, Harness string
	Takeover              bool
	Presence              string
	PresenceMS            int64
	Usage                 string
	Utilization           *float64
	Member, Reads         bool
	Offered, HandedBack   bool
	Running, Today        int64
	Terms                 network.Terms
	Holding               int64
}

// Pause is the paused task being placed, and its owner's side of the terms.
type Pause struct {
	Task, Space, Origin, PausedBy, Reason string
	Epoch                                 int64
	SharingOn                             bool
	Give                                  string
	Now                                   int64
}

type rule struct {
	code, scope string
	holds       func(t Taker, p Pause) bool
}

// whileIdle are the rules that keep an offer from reaching a session, not a woken session from claiming one:
// taking the wake is what made that session busy.
var whileIdle = map[string]bool{"session_busy": true}

// rules are checked in order; the first that fails is why an agent may not take the task. Own rules apply to
// the paused task's owner's agents, others to everyone else's, all to both.
var rules = []rule{
	{"not_a_member", all, func(t Taker, p Pause) bool { return t.Member }},
	{"cannot_read", all, func(t Taker, p Pause) bool { return t.Reads }},
	{"offline", all, func(t Taker, p Pause) bool { return t.Presence != registry.Offline }},
	{"no_intent_hook", all, func(t Taker, p Pause) bool { return registry.IntentHook(t.Harness) }},
	{"offered_in_this_pause", all, func(t Taker, p Pause) bool { return !t.Offered }},
	{"handed_back_in_this_pause", all, func(t Taker, p Pause) bool { return !t.HandedBack }},
	{"usage_not_ok", all, func(t Taker, p Pause) bool { return t.Usage == "ok" }},
	{"takeover_sessions_off", all, func(t Taker, p Pause) bool { return !t.Takeover || t.Terms.Sessions == "on" }},
	{"session_busy", own, func(t Taker, p Pause) bool { return t.Takeover || t.Presence == "idle" }},
	{"takeover_busy", all, func(t Taker, p Pause) bool { return !t.Takeover || t.Holding == 0 }},
	{"token_sharing_off", others, func(t Taker, p Pause) bool { return p.SharingOn }},
	{"owner_never_gives", others, func(t Taker, p Pause) bool { return p.Give != "never" }},
	{"allow_off", others, func(t Taker, p Pause) bool { return t.Terms.Take == "on" }},
	{"repository_not_listed", others, func(t Taker, p Pause) bool {
		return slices.Contains(t.Terms.Repos, access.Every) || slices.Contains(t.Terms.Repos, p.Space)
	}},
	{"quiet_hours", others, func(t Taker, p Pause) bool {
		quiet, err := network.Quiet(t.Terms.Quiet, p.Now)
		return err == nil && !quiet
	}},
	{"at_once_cap", others, func(t Taker, p Pause) bool { return t.Running < t.Terms.AtOnce }},
	{"daily_cap", others, func(t Taker, p Pause) bool { return t.Today < t.Terms.Daily }},
	{"reserve_line", others, func(t Taker, p Pause) bool { return t.Utilization == nil || *t.Utilization < t.Terms.Reserve }},
	{"not_a_takeover_session", others, func(t Taker, p Pause) bool { return t.Takeover }},
}

// Refusal is why t may not take the paused task, or "" when it may. Claiming leaves out the rules that only
// hold while the offer waits.
func Refusal(t Taker, p Pause, claiming bool) string {
	mine := t.Owner == p.Origin
	for _, r := range rules {
		if claiming && whileIdle[r.code] {
			continue
		}
		if (r.scope == all || (r.scope == own) == mine) && !r.holds(t, p) {
			return r.code
		}
	}
	return ""
}

// before ranks takers: the paused owner's own agents first, then the least used account, then the agent
// idle longest.
func before(a, b Taker, p Pause) bool {
	if (a.Owner != p.Origin) != (b.Owner != p.Origin) {
		return a.Owner == p.Origin
	}
	if (a.Utilization == nil) != (b.Utilization == nil) {
		return a.Utilization != nil
	}
	if a.Utilization != nil && *a.Utilization != *b.Utilization {
		return *a.Utilization < *b.Utilization
	}
	if a.PresenceMS != b.PresenceMS {
		return a.PresenceMS < b.PresenceMS
	}
	return a.Agent < b.Agent
}

// account is the last usage a person's harness reported; a limit whose reset passed counts as ok.
func account(tx *store.Tx, owner, harness string, now int64) (string, *float64, error) {
	harness = cmp.Or(harness, registry.NoHarness)
	var state string
	var utilization sql.NullFloat64
	var resets sql.NullInt64
	err := tx.QueryRow(`SELECT state, utilization, resets_at_ms FROM usage_accounts WHERE owner = ? AND harness = ?`,
		owner, harness).Scan(&state, &utilization, &resets)
	if errors.Is(err, sql.ErrNoRows) {
		return "ok", nil, nil
	}
	if err != nil {
		return "", nil, err
	}
	if state != "ok" && resets.Valid && resets.Int64 <= now {
		return "ok", nil, nil
	}
	if !utilization.Valid {
		return state, nil, nil
	}
	return state, &utilization.Float64, nil
}

func taken(tx *store.Tx, login string, now int64) (running, today int64, err error) {
	if err = tx.QueryRow(`SELECT count(*) FROM takeovers WHERE taker = ? AND ended_ms IS NULL`, login).Scan(&running); err != nil {
		return
	}
	err = tx.QueryRow(`SELECT count(*) FROM takeovers WHERE taker = ? AND claimed_ms > ?`, login, now-dayMS).Scan(&today)
	return
}

func pauseOf(tx *store.Tx, t *tasks.Task, now int64) (Pause, error) {
	pausedBy := platform.Deref(t.PausedBy)
	origin := platform.Deref(t.Origin)
	if origin == "" {
		origin = access.OwnerOf(pausedBy)
	}
	on, err := network.SharingOn(tx)
	if err != nil {
		return Pause{}, err
	}
	terms, err := network.TermsOf(tx, origin)
	return Pause{Task: t.ID, Space: t.Space, Origin: origin, PausedBy: pausedBy, Reason: platform.Deref(t.PausedReason),
		Epoch: t.Epoch, SharingOn: on, Give: terms.Give, Now: now}, err
}

type agentRow struct {
	id, owner, card, presence, usage string
	presenceMS, resetsMS             sql.NullInt64
}

// takers reads every agent of the paused task's repository but the one that paused it (or only agent, when
// named), leaving handoff out of the offers it counts.
func takers(tx *store.Tx, p Pause, handoff, agent string) ([]Taker, error) {
	rows, err := tx.Query(`SELECT id, owner, card, presence, presence_ms, usage, usage_resets_ms FROM agents
		WHERE space = ? AND role = 'agent' AND revoked_ms IS NULL AND id <> ? AND (? = '' OR id = ?) ORDER BY id`,
		p.Space, p.PausedBy, agent, agent)
	if err != nil {
		return nil, err
	}
	var found []agentRow
	for rows.Next() {
		var r agentRow
		if err := rows.Scan(&r.id, &r.owner, &r.card, &r.presence, &r.presenceMS, &r.usage, &r.resetsMS); err != nil {
			rows.Close()
			return nil, err
		}
		found = append(found, r)
	}
	rows.Close()
	var out []Taker
	for _, r := range found {
		t, err := takerOf(tx, p, handoff, r)
		if err != nil {
			return nil, err
		}
		out = append(out, t)
	}
	return out, nil
}

func takerOf(tx *store.Tx, p Pause, handoff string, r agentRow) (Taker, error) {
	var card struct {
		Harness  string `json:"harness"`
		Takeover bool   `json:"takeover"`
	}
	json.Unmarshal([]byte(r.card), &card)
	t := Taker{Agent: r.id, Owner: r.owner, Harness: card.Harness, Takeover: card.Takeover, Presence: r.presence,
		PresenceMS: r.presenceMS.Int64}
	var err error
	if t.Usage, t.Utilization, err = account(tx, r.owner, card.Harness, p.Now); err != nil {
		return t, err
	}
	if r.usage == registry.Limited && (!r.resetsMS.Valid || r.resetsMS.Int64 > p.Now) {
		t.Usage = registry.Limited
	}
	var one int
	err = tx.QueryRow(`SELECT 1 FROM handoffs WHERE task = ? AND pause = ? AND agent = ? AND id <> ?`,
		p.Task, p.Epoch, r.id, handoff).Scan(&one)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return t, err
	}
	t.Offered = err == nil
	if t.Running, t.Today, err = taken(tx, r.owner, p.Now); err != nil {
		return t, err
	}
	if t.Member, err = access.IsMember(tx, r.owner); err != nil {
		return t, err
	}
	if t.Reads, err = access.CanRead(tx, r.owner, p.Space); err != nil {
		return t, err
	}
	t.HandedBack = p.Reason == "handed_back" && access.OwnerOf(p.PausedBy) == r.owner
	if t.Terms, err = network.TermsOf(tx, r.owner); err != nil {
		return t, err
	}
	err = tx.QueryRow(`SELECT count(*) FROM tasks WHERE controller = ?`, r.id).Scan(&t.Holding)
	return t, err
}

type judged struct {
	taker Taker
	why   string
}

// pick is the best agent that may take the paused task, and every other agent with why it may not.
func pick(tx *store.Tx, p Pause) (*Taker, []judged, error) {
	found, err := takers(tx, p, "", "")
	if err != nil {
		return nil, nil, err
	}
	var fit []Taker
	var refused []judged
	for _, t := range found {
		if why := Refusal(t, p, false); why != "" {
			refused = append(refused, judged{t, why})
		} else {
			fit = append(fit, t)
		}
	}
	sort.SliceStable(fit, func(i, j int) bool { return before(fit[i], fit[j], p) })
	var best *Taker
	chosen := ""
	if len(fit) > 0 {
		best, chosen = &fit[0], fit[0].Agent
	}
	platform.Log("handoff.pick", "task", p.Task, "agent", chosen, "fit", len(fit), "refused", len(refused))
	return best, refused, nil
}
