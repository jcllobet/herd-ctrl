// Package registry is the hub component for agent registration, presence and usage.
package registry

import (
	"cmp"
	"database/sql"
	"encoding/json"
	"errors"
	"regexp"
	"slices"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	Offline        = "offline"
	Limited        = "limited"
	OfflineAfterMS = 60 * 1000
	Timeout        = "NO_HEARTBEAT_60S"
	resetHorizonMS = 8 * 24 * 60 * 60 * 1000
)

var (
	presence = chart.Load("presence")
	usage    = chart.Load("usage")

	// view is what a person sees of each presence state.
	view = map[string]string{"offline": "offline", "idle": "idle", "asleep": "closed",
		"busy_interruptible": "busy", "busy_uninterruptible": "busy"}
	// Reasons a message waits, most telling first.
	Reasons = []string{"busy", "no_session", "limited", "offline"}
	waiting = map[string]string{"busy": "busy", "closed": "no_session", "limited": "limited", "offline": "offline"}

	// Signals maps each signal to its presence event; waiter signals only refresh seen_ms. The last five
	// come from the hub itself (webhooks) and never from the signal route, whose schema leaves them out.
	Signals = map[string]string{
		"session_start": "SESSION_START", "prompt": "PROMPT", "tool_start": "TOOL_START", "tool_end": "TOOL_END",
		"turn_end": "TURN_END", "session_end": "SESSION_END", "heartbeat": "HEARTBEAT",
		"waiter_open": "", "waiter_closed": "",
		"webhook_healthy": "WEBHOOK_HEALTHY", "wake": "WAKE", "run_end": "RUN_END", "webhook_fails_3x": "WEBHOOK_FAILS_3X",
	}
)

// OnPresence hears every shown-state change of an agent, inside the transaction that made it. Components
// above registry add to it in their init.
var OnPresence []func(tx *store.Tx, agent, before, after string) error

// RegisterAgent stores a card with a fresh token (or token) and announces an agent new to a repository.
func RegisterAgent(tx *store.Tx, card map[string]any, role, token string) (string, error) {
	token, isNew, err := access.Register(tx, card, role, token)
	if err != nil {
		return "", err
	}
	if space, _ := card["space"].(string); isNew && space != "" {
		agent, _ := card["agent"].(string)
		if _, err := events.Append(tx, space, "agent.joined", agent, "", card); err != nil {
			return "", err
		}
	}
	return token, nil
}

// AddIdentity stores a name that sends messages but holds no token, such as the hub or an answering fork.
func AddIdentity(tx *store.Tx, card map[string]any) error {
	raw, _ := json.Marshal(card)
	now := platform.NowMS()
	agent, owner := card["agent"].(string), card["owner"].(string)
	res, err := tx.Exec(`INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms)
		VALUES (?, ?, NULL, 'owner', ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING`, agent, owner, string(raw), "none:"+agent, now, now)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n > 0 {
		access.AgentsChanged(tx)
	}
	return nil
}

// Revoke ends every token of owner and lists the agents among them.
func Revoke(tx *store.Tx, owner string) ([]string, error) {
	rows, err := tx.Query(`SELECT id, role FROM agents WHERE owner = ? AND revoked_ms IS NULL ORDER BY id`, owner)
	if err != nil {
		return nil, err
	}
	var agents []string
	for rows.Next() {
		var id, role string
		if err := rows.Scan(&id, &role); err != nil {
			rows.Close()
			return nil, err
		}
		if access.AgentRole(role) {
			agents = append(agents, id)
		}
	}
	rows.Close()
	if _, err := tx.Exec(`UPDATE agents SET revoked_ms = ? WHERE owner = ? AND revoked_ms IS NULL`, platform.NowMS(), owner); err != nil {
		return nil, err
	}
	access.AgentsChanged(tx)
	return agents, nil
}

func NoAgent(agent string) error {
	return platform.Errorf("not_found", "Register it with POST /v1/agents/register first.", "no agent %s", agent)
}

type agentRow struct {
	ID, Space, Presence, Usage string
	ResetsMS                   *int64
	Card                       map[string]any
}

func row(tx *store.Tx, agent string) (*agentRow, error) {
	var r agentRow
	var resets sql.NullInt64
	var card string
	err := tx.QueryRow(`SELECT id, space, presence, usage, usage_resets_ms, card FROM agents
		WHERE id = ? AND `+access.AgentRows, agent).Scan(&r.ID, &r.Space, &r.Presence, &r.Usage, &resets, &card)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, NoAgent(agent)
	}
	if err != nil {
		return nil, err
	}
	if resets.Valid {
		r.ResetsMS = &resets.Int64
	}
	json.Unmarshal([]byte(card), &r.Card)
	return &r, nil
}

// RecordSignal moves the agent's presence by the signal's event when the chart allows it, and returns it.
func RecordSignal(tx *store.Tx, agent, signal string) (string, error) {
	event, known := Signals[signal]
	if !known {
		return "", platform.Errorf("invalid_input", "Use one of the signals in signal@1.", "$.signal: unknown signal '%s'", signal)
	}
	r, err := row(tx, agent)
	if err != nil {
		return "", err
	}
	if _, err := tx.Exec(`UPDATE agents SET seen_ms = ? WHERE id = ?`, platform.NowMS(), agent); err != nil {
		return "", err
	}
	moved, ok := presence.Take(r.Presence, event)
	if !ok {
		platform.Log("presence.unchanged", "agent", agent, "presence", r.Presence, "signal", signal)
		return r.Presence, nil
	}
	if err := move(tx, r, moved, agent); err != nil {
		return "", err
	}
	platform.Log("presence.changed", "agent", agent, "presence", moved, "signal", signal)
	return moved, nil
}

// Shown is the state people see: limited while out of usage, else the presence's view.
func Shown(presenceState, usageState string) string {
	if usageState == Limited && presenceState != Offline {
		return Limited
	}
	return view[presenceState]
}

// WaitingReason says why a message to an agent in shown state waits, or "" when it need not.
func WaitingReason(shown string) string { return waiting[shown] }

func move(tx *store.Tx, r *agentRow, moved, actor string) error {
	if _, err := tx.Exec(`UPDATE agents SET presence = ?, presence_ms = ? WHERE id = ?`, moved, platform.NowMS(), r.ID); err != nil {
		return err
	}
	return tell(tx, r, actor, Shown(r.Presence, r.Usage), Shown(moved, r.Usage), map[string]any{"presence": moved})
}

func tell(tx *store.Tx, r *agentRow, actor, before, after string, data map[string]any) error {
	data["agent"] = r.ID
	if _, err := events.Append(tx, r.Space, "agent.presence", actor, "", data); err != nil {
		return err
	}
	for _, w := range OnPresence {
		if err := w(tx, r.ID, before, after); err != nil {
			return err
		}
	}
	return nil
}

// NoHarness keys the usage account of an agent whose card names no harness.
const NoHarness = "none"

// intentHook are the harnesses whose hooks ask Pastor for an intent before every edit; only they may take or
// resume a task someone else's session was holding.
var intentHook = map[string]bool{"claude-code": true, "codex": true}

// IntentHook says whether a harness asks Pastor before every edit.
func IntentHook(harness string) bool { return intentHook[harness] }

// EditsUnderIntent says whether the agent's own harness asks Pastor before every edit.
func EditsUnderIntent(tx *store.Tx, agent string) (bool, error) {
	card, err := CardOf(tx, agent)
	if err != nil {
		return false, err
	}
	harness, _ := card["harness"].(string)
	return IntentHook(harness), nil
}

// TypicalReplyMS is how long an agent's card says it usually takes to answer, or 0.
func TypicalReplyMS(card map[string]any) int64 {
	reach, _ := card["reach"].(map[string]any)
	s, _ := reach["typical_reply_s"].(float64)
	return int64(s) * 1000
}

// ResetAt keeps a reset time only if it is in the next eight days; anything else is unknown.
func ResetAt(ms *int64) *int64 {
	if ms == nil || *ms < 1 || *ms > platform.NowMS()+resetHorizonMS {
		return nil
	}
	return ms
}

type Usage struct {
	State       string   `json:"state"`
	Utilization *float64 `json:"utilization"`
	Window      *string  `json:"window"`
	ResetsAtMS  *int64   `json:"resets_at_ms"`
	Source      string   `json:"source"`
}

// usageMoves are the chart events a report takes from the stored state. A plain turn that went through
// (turn_ok without a utilization) says nothing about a warning line, so it does not end low.
func usageMoves(was string, u Usage) []string {
	switch {
	case was == u.State:
		return nil
	case u.State == "limited":
		return []string{"HARD_LIMIT"}
	case was == "ok":
		return []string{"WARNING_LINE"}
	case was == "low" && u.Source == "turn_ok" && u.Utilization == nil:
		return nil
	case was == "low":
		return []string{"RESUMED"}
	case u.Source == "turn_ok":
		return []string{"TURN_OK"}
	case u.State == "ok":
		return []string{"WINDOW_RESETS"}
	default: // limited, then a new window already past its warning line
		return []string{"WINDOW_RESETS", "WARNING_LINE"}
	}
}

// SetUsage records a usage report for agent: the agent's usage state on the usage chart, and its account's
// last report (where a plain ok never hides an earlier low).
func SetUsage(tx *store.Tx, agent string, u Usage) (map[string]any, error) {
	r, err := row(tx, agent)
	if err != nil {
		return nil, err
	}
	var resets *int64
	if u.State != "ok" {
		resets = ResetAt(u.ResetsAtMS)
	}
	state := r.Usage
	for _, event := range usageMoves(r.Usage, u) {
		if state, err = usage.Move(state, event); err != nil {
			return nil, err
		}
	}
	var stored *int64
	if state == Limited {
		stored = resets
	}
	if state != r.Usage || !sameMS(stored, r.ResetsMS) {
		if _, err := tx.Exec(`UPDATE agents SET usage = ?, usage_resets_ms = ?, usage_source = ? WHERE id = ?`,
			state, stored, u.Source, agent); err != nil {
			return nil, err
		}
		if err := tell(tx, r, agent, Shown(r.Presence, r.Usage), Shown(r.Presence, state), map[string]any{
			"presence": r.Presence, "usage": state, "resets_at_ms": resets, "source": u.Source}); err != nil {
			return nil, err
		}
	}
	harness, _ := r.Card["harness"].(string)
	harness = cmp.Or(harness, NoHarness)
	if _, err := tx.Exec(`INSERT INTO usage_accounts(owner, harness, state, utilization, window, resets_at_ms, source, at_ms)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(owner, harness) DO UPDATE SET state = excluded.state,
		utilization = excluded.utilization, window = excluded.window, resets_at_ms = excluded.resets_at_ms,
		source = excluded.source, at_ms = excluded.at_ms
		WHERE NOT (excluded.state = 'ok' AND excluded.utilization IS NULL AND usage_accounts.state = 'low')`,
		r.Card["owner"], harness, u.State, u.Utilization, u.Window, resets, u.Source, platform.NowMS()); err != nil {
		return nil, err
	}
	platform.Log("presence.usage", "agent", agent, "usage", u.State, "utilization", u.Utilization, "resets_at_ms", resets,
		"source", u.Source)
	return map[string]any{"agent": agent, "state": Shown(r.Presence, state), "usage": u.State,
		"utilization": u.Utilization, "resets_at_ms": resets}, nil
}

// timesOut are the presence states the chart takes offline when the heartbeat stops.
var timesOut = func() []any {
	var out []any
	for _, s := range presence.States {
		if _, ok := presence.Next(s, Timeout); ok {
			out = append(out, s)
		}
	}
	return out
}()

// OwnerShown lists the shown states of owner's live agents in space.
func OwnerShown(tx *store.Tx, owner, space string) ([]string, error) {
	return store.Rows(tx, func(row store.Scanner) (string, error) {
		var p, u string
		err := row.Scan(&p, &u)
		return Shown(p, u), err
	}, `SELECT presence, usage FROM agents WHERE owner = ? AND space = ? AND revoked_ms IS NULL ORDER BY id`, owner, space)
}

func sameMS(a, b *int64) bool { return (a == nil && b == nil) || (a != nil && b != nil && *a == *b) }

// ExpirePresence takes every session agent that sent nothing for a minute offline. Hosted agents have no
// daemon to beat, so they never time out.
func ExpirePresence(db *store.DB) error {
	return db.Write(func(tx *store.Tx) error {
		args := append(slices.Clone(timesOut), platform.NowMS()-OfflineAfterMS)
		rows, err := tx.Query(`SELECT id, space, presence, usage FROM agents WHERE role = 'agent' AND presence IN (`+
			store.Placeholders(len(timesOut))+`) AND coalesce(seen_ms, 0) <= ?`, args...)
		if err != nil {
			return err
		}
		var due []*agentRow
		for rows.Next() {
			r := &agentRow{}
			if err := rows.Scan(&r.ID, &r.Space, &r.Presence, &r.Usage); err != nil {
				rows.Close()
				return err
			}
			due = append(due, r)
		}
		rows.Close()
		for _, r := range due {
			moved, err := presence.Move(r.Presence, Timeout)
			if err != nil {
				return err
			}
			if err := move(tx, r, moved, access.Hub); err != nil {
				return err
			}
			platform.Log("presence.timed_out", "agent", r.ID, "was", r.Presence)
		}
		return nil
	})
}

// SetWebhook stores a hosted agent's webhook; a healthy webhook wakes an offline agent to asleep.
func SetWebhook(tx *store.Tx, agent, url, secret string) (string, error) {
	r, err := row(tx, agent)
	if err != nil {
		return "", err
	}
	state := r.Presence
	if to, ok := presence.Take(r.Presence, Signals["webhook_healthy"]); ok {
		state = to
	}
	if _, err := tx.Exec(`UPDATE agents SET webhook_url = ?, webhook_secret = ?, presence = ?, presence_ms = ? WHERE id = ?`,
		url, secret, state, platform.NowMS(), agent); err != nil {
		return "", err
	}
	return state, tell(tx, r, agent, Shown(r.Presence, r.Usage), Shown(state, r.Usage), map[string]any{"presence": state})
}

func PresenceOf(tx *store.Tx, agent string) (string, error) {
	r, err := row(tx, agent)
	if err != nil {
		return "", err
	}
	return r.Presence, nil
}

func ShownOf(tx *store.Tx, agent string) (string, error) {
	r, err := row(tx, agent)
	if err != nil {
		return "", err
	}
	return Shown(r.Presence, r.Usage), nil
}

func CardOf(tx *store.Tx, agent string) (map[string]any, error) {
	r, err := row(tx, agent)
	if err != nil {
		return nil, err
	}
	return r.Card, nil
}

func LiveSessions(tx *store.Tx, owner, space string) ([]string, error) {
	return tx.Strings(`SELECT id FROM agents WHERE owner = ? AND space = ? AND role = 'agent' AND presence <> ?
		AND revoked_ms IS NULL ORDER BY presence_ms DESC, id`, owner, space, Offline)
}

type AgentSummary struct {
	Agent, Owner, Kind, Presence, Shown string
}

func AgentsIn(tx *store.Tx, space string) ([]AgentSummary, error) {
	rows, err := tx.Query(`SELECT id, owner, card, presence, usage FROM agents WHERE space = ? AND revoked_ms IS NULL
		ORDER BY id`, space)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []AgentSummary
	for rows.Next() {
		var a AgentSummary
		var card, usageState string
		if err := rows.Scan(&a.Agent, &a.Owner, &card, &a.Presence, &usageState); err != nil {
			return nil, err
		}
		var c map[string]any
		json.Unmarshal([]byte(card), &c)
		a.Kind, _ = c["kind"].(string)
		a.Shown = Shown(a.Presence, usageState)
		out = append(out, a)
	}
	return out, rows.Err()
}

// RegisteredIn reports whether an agent id (owner/...) or any agent of an owner is registered in space.
func RegisteredIn(tx *store.Tx, identity, space string) (bool, error) {
	column := "owner"
	if access.IsAgentID(identity) {
		column = "id"
	}
	var one int
	err := tx.QueryRow(`SELECT 1 FROM agents WHERE `+column+` = ? AND space = ? AND `+access.AgentRows+`
		AND revoked_ms IS NULL LIMIT 1`, identity, space).Scan(&one)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	return err == nil, err
}

const agentSpace = `SELECT space FROM agents WHERE id = ? AND ` + access.AgentRows

// ByAgent scopes a route to the repository of the agent id names.
func ByAgent(id func(ctx *hub.Ctx) string) hub.Scope { return hub.ByRow(agentSpace, id, NoAgent) }

func AgentSpace(tx *store.Tx, agent string) (string, error) {
	var space string
	err := tx.QueryRow(agentSpace, agent).Scan(&space)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	return space, err
}

var agentID = regexp.MustCompile(`^/[A-Za-z0-9][A-Za-z0-9._-]*(#[A-Za-z0-9._-]+)?$`)

func register(ctx *hub.Ctx) (any, error) {
	var card map[string]any
	if err := ctx.Decode(&card); err != nil {
		return nil, err
	}
	owner, _ := card["owner"].(string)
	if owner != ctx.Caller.Owner {
		return nil, platform.Errorf("forbidden", "Register agents under your own owner name.",
			"%s cannot register agents for %s", ctx.Caller.Agent, owner)
	}
	agent, _ := card["agent"].(string)
	if rest, ok := strings.CutPrefix(agent, owner); !ok || !agentID.MatchString(rest) {
		return nil, platform.Errorf("invalid_input", "Use an id such as "+owner+"/codex#<session> or "+owner+"/grok.",
			"$.agent: must be owner/harness#session or owner/name")
	}
	card["space"] = ctx.Repo
	role := "agent"
	if card["kind"] == "hosted_agent" {
		role = "hosted"
	}
	return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
		token, err := RegisterAgent(tx, card, role, "")
		card["token"] = token
		return card, err
	})
}

func cardSpace(tx *store.Tx, ctx *hub.Ctx) (string, error) {
	var card struct{ Space string }
	ctx.Decode(&card)
	space := hub.NormalizeSpace(card.Space)
	if space == "" {
		return "", platform.Errorf("invalid_input", "Send the project's git remote; the network space holds talk, not agents.",
			"$.space: empty once normalized")
	}
	if space == access.Network {
		return "", platform.Errorf("invalid_input", "Send the project's git remote; the network space holds talk, not agents.",
			"$.space: not a repository")
	}
	return space, nil
}

func presenceSpace(tx *store.Tx, ctx *hub.Ctx) (string, error) {
	named := ctx.Query["space"]
	if named == "" {
		named = ctx.Caller.Space
	}
	space := hub.NormalizeSpace(named)
	if space == "" {
		return "", platform.Errorf("invalid_input", "Name the space, such as ?space=github.com/org/repo.", "space: required")
	}
	return space, nil
}

func presenceList(ctx *hub.Ctx) (any, error) {
	out := []map[string]any{}
	err := ctx.DB.Read(func(tx *store.Tx) error {
		rows, err := tx.Query(`SELECT id, owner, card, presence, usage, usage_resets_ms, seen_ms FROM agents WHERE space = ?
			AND `+access.AgentRows+` AND revoked_ms IS NULL ORDER BY id`, ctx.Repo)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var id, owner, card, p, u string
			var resets, seen sql.NullInt64
			if err := rows.Scan(&id, &owner, &card, &p, &u, &resets, &seen); err != nil {
				return err
			}
			var c map[string]any
			json.Unmarshal([]byte(card), &c)
			item := map[string]any{"handle": id, "owner": owner, "harness": c["harness"], "state": Shown(p, u),
				"last_seen_ms": store.Nullable(seen)}
			if u == Limited {
				item["resets_at_ms"] = store.Nullable(resets)
			}
			out = append(out, item)
		}
		return rows.Err()
	})
	return out, err
}

func signal(ctx *hub.Ctx) (any, error) {
	var body struct{ Signal string }
	ctx.Decode(&body)
	return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
		state, err := RecordSignal(tx, ctx.Caller.Agent, body.Signal)
		return map[string]any{"agent": ctx.Caller.Agent, "presence": state}, err
	})
}

func usageReport(ctx *hub.Ctx) (any, error) {
	if ctx.Query["handle"] != ctx.Caller.Agent {
		return nil, platform.Errorf("forbidden", "Post to /v1/agents/{your own handle}/usage.",
			"%s reports usage only for itself", ctx.Caller.Agent)
	}
	var u Usage
	if err := ctx.Decode(&u); err != nil {
		return nil, err
	}
	return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return SetUsage(tx, ctx.Caller.Agent, u) })
}

func Register(h *hub.Hub) {
	h.Add("registry",
		hub.Route{Method: "POST", Path: "/v1/agents/{handle}/usage", Roles: []string{"agent", "hosted"}, Scope: hub.Own,
			Schema: "usage@1", Handle: usageReport},
		hub.Route{Method: "POST", Path: "/v1/agents/register", Roles: []string{"owner"}, Scope: hub.ByFunc(cardSpace, nil),
			Schema: "agent_card@1", Handle: register},
		hub.Route{Method: "POST", Path: "/v1/agents/signal", Roles: []string{"agent"}, Scope: hub.Own,
			Schema: "signal@1", Handle: signal},
		hub.Route{Method: "GET", Path: "/v1/presence", Roles: []string{"owner", "frontend", "agent", "hosted"},
			Scope: hub.ByFunc(presenceSpace, nil), Handle: presenceList},
	)
	h.AddTick(hub.Tick{Name: "registry.expire_presence", Run: ExpirePresence})
}
