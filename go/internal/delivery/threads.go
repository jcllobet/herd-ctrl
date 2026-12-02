package delivery

import (
	"crypto/hmac"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"slices"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// joinRules say how a party joins a thread in each phase of its decision ("" for no decision).
var joinRules = map[string]string{"": "free", "open": "free", "context": "free", "resolving": "consent",
	"escalated": "refused", "agreed": "refused", "vetoed": "refused", "closed": "free", "timed_out": "free"}

// DecisionOf is the current decision of a thread (as decision@1) and that decision's record, or nil for each
// it has none. The decisions layer sets it in its init.
var DecisionOf = func(tx *store.Tx, thread, space string) (decision, record map[string]any, err error) {
	return nil, nil, nil
}

type Participant struct {
	Agent string `json:"agent"`
	Role  string `json:"role"`
}

// Thread is a thread as thread@1.
type Thread struct {
	ID           string        `json:"id"`
	Space        string        `json:"space"`
	App          string        `json:"app"`
	Topic        string        `json:"topic"`
	Participants []Participant `json:"participants"`
	Decision     *string       `json:"decision"`
	CreatedMS    int64         `json:"created_ms"`
}

// DerivedID is an id no client can predict or forge, the same for the same parts.
func DerivedID(tx *store.Tx, prefix string, parts ...string) (string, error) {
	var secret string
	if err := tx.QueryRow(`SELECT secret FROM hub_secret WHERE id = 1`).Scan(&secret); err != nil {
		return "", err
	}
	key, _ := hex.DecodeString(secret)
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte("id|" + strings.Join(parts, "|")))
	return prefix + hex.EncodeToString(mac.Sum(nil))[:26], nil
}

func noThread(thread string) error {
	return platform.Errorf("not_found", "Use a thread id from thread.opened or /v1/threads/open.", "no thread %s", thread)
}

type threadRow struct {
	ID, Space, App, Topic string
	CreatedMS             int64
}

func rowOf(tx *store.Tx, thread, space string) (*threadRow, error) {
	var r threadRow
	err := tx.QueryRow(`SELECT id, space, app, topic, created_ms FROM threads WHERE id = ? AND space = ?`, thread, space).
		Scan(&r.ID, &r.Space, &r.App, &r.Topic, &r.CreatedMS)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, noThread(thread)
	}
	return &r, err
}

func whoIsIn(tx *store.Tx, space string) (string, error) {
	known, err := registry.AgentsIn(tx, space)
	if err != nil {
		return "", err
	}
	var names []string
	for _, k := range known {
		names = append(names, k.Agent+" ("+k.Presence+")")
	}
	if len(names) == 0 {
		return "Agents in " + space + ": none yet.", nil
	}
	return "Agents in " + space + ": " + strings.Join(names, ", ") + ".", nil
}

func requireInSpace(tx *store.Tx, space string, agents []string) error {
	known, err := registry.AgentsIn(tx, space)
	if err != nil {
		return err
	}
	in := map[string]bool{}
	for _, k := range known {
		in[k.Agent] = true
	}
	var missing []string
	for _, a := range agents {
		if !in[a] {
			missing = append(missing, a)
		}
	}
	if len(missing) == 0 {
		return nil
	}
	hint, err := whoIsIn(tx, space)
	if err != nil {
		return err
	}
	return platform.Errorf("not_found", hint, "no agent %s in %s", strings.Join(missing, ", "), space)
}

// Participants lists who is in a thread now, in the order they joined.
func Participants(tx *store.Tx, thread string) ([]Participant, error) {
	rows, err := tx.Query(`SELECT agent, role FROM participants WHERE thread = ? AND left_ms IS NULL
		ORDER BY joined_ms, rowid`, thread)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Participant{}
	for rows.Next() {
		var p Participant
		if err := rows.Scan(&p.Agent, &p.Role); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

func view(tx *store.Tx, r *threadRow, decision map[string]any) (*Thread, error) {
	parts, err := Participants(tx, r.ID)
	if err != nil {
		return nil, err
	}
	t := &Thread{ID: r.ID, Space: r.Space, App: r.App, Topic: r.Topic, Participants: parts, CreatedMS: r.CreatedMS}
	if decision != nil {
		id, _ := decision["id"].(string)
		t.Decision = &id
	}
	return t, nil
}

func ThreadView(tx *store.Tx, thread, space string) (*Thread, error) {
	r, err := rowOf(tx, thread, space)
	if err != nil {
		return nil, err
	}
	decision, _, err := DecisionOf(tx, thread, space)
	if err != nil {
		return nil, err
	}
	return view(tx, r, decision)
}

// OpenThread opens a thread among agents of space, or joins them to the thread id if it exists.
func OpenThread(tx *store.Tx, space, app, topic, openedBy string, parties, observers []string, id string) (*Thread, error) {
	var members []Participant
	names := map[string]bool{}
	for _, a := range parties {
		members = append(members, Participant{a, "party"})
	}
	for _, a := range observers {
		members = append(members, Participant{a, "observer"})
	}
	var all []string
	for _, m := range members {
		names[m.Agent] = true
		all = append(all, m.Agent)
	}
	if len(parties) == 0 || len(names) != len(members) {
		return nil, platform.Errorf("invalid_input", "Pass each agent once, as a party or as an observer.",
			"a thread needs a party and names each agent once")
	}
	if err := requireInSpace(tx, space, all); err != nil {
		return nil, err
	}
	if id == "" {
		id = platform.NewID("t_")
	}
	var one int
	if tx.QueryRow(`SELECT 1 FROM threads WHERE id = ? AND space = ?`, id, space).Scan(&one) == nil {
		for _, m := range members {
			if _, err := Join(tx, id, space, m.Agent, m.Role, nil); err != nil {
				return nil, err
			}
		}
		return ThreadView(tx, id, space)
	}
	return indexThread(tx, space, app, topic, openedBy, id, members, true)
}

// IndexThread opens a thread nobody has joined yet, such as a task's. Unannounced, it streams no
// thread.opened: a suggestion's thread stays out of sight until a reader accepts it.
func IndexThread(tx *store.Tx, space, app, topic, openedBy, id string, announce bool) (*Thread, error) {
	return indexThread(tx, space, app, topic, openedBy, id, nil, announce)
}

func indexThread(tx *store.Tx, space, app, topic, openedBy, id string, members []Participant, announce bool) (*Thread, error) {
	if members == nil {
		members = []Participant{}
	}
	t := &Thread{ID: id, Space: space, App: app, Topic: topic, Participants: members, CreatedMS: platform.NowMS()}
	if _, err := tx.Exec(`INSERT INTO threads(id, space, app, topic, opened_by, created_ms) VALUES (?, ?, ?, ?, ?, ?)`,
		id, space, app, topic, openedBy, t.CreatedMS); err != nil {
		return nil, err
	}
	for _, m := range members {
		if _, err := tx.Exec(`INSERT INTO participants(thread, agent, role, joined_ms) VALUES (?, ?, ?, ?)`,
			id, m.Agent, m.Role, t.CreatedMS); err != nil {
			return nil, err
		}
	}
	if !announce {
		return t, nil
	}
	_, err := events.Append(tx, space, "thread.opened", openedBy, id, t)
	return t, err
}

// Opening is the repository a new thread goes in: an agent caller's own, else that of the first agent the
// owner names.
var Opening = hub.ByFunc(func(tx *store.Tx, ctx *hub.Ctx) (string, error) {
	if ctx.Caller.Space != "" {
		return ctx.Caller.Space, nil
	}
	first := firstAgent(ctx)
	if first == "" {
		return "", platform.Errorf("invalid_input", "The thread goes in that agent's space.", "$.with: an owner names at least one agent")
	}
	space, err := registry.AgentSpace(tx, first)
	if err == nil && space == "" {
		err = registry.NoAgent(first)
	}
	return space, err
}, func(ctx *hub.Ctx) error {
	if ctx.Caller.Space != "" {
		return nil
	}
	return registry.NoAgent(firstAgent(ctx))
})

func firstAgent(ctx *hub.Ctx) string {
	var body struct{ With []string }
	ctx.Decode(&body)
	for _, name := range body.With {
		if access.IsAgentID(name) {
			return name
		}
	}
	return ""
}

// OpenWith opens a thread between the caller (when it is an agent) and the named agents or owners'
// live sessions, all of whom must be able to read space.
func OpenWith(tx *store.Tx, c *access.Caller, space, app, topic string, names []string, clientID string) (*Thread, error) {
	var parties []string
	if c.Space != "" {
		parties = append(parties, c.Agent)
	}
	for _, name := range names {
		found := []string{name}
		if !access.IsAgentID(name) {
			var err error
			if found, err = registry.LiveSessions(tx, name, space); err != nil {
				return nil, err
			}
		}
		if len(found) == 0 {
			hint, err := whoIsIn(tx, space)
			if err != nil {
				return nil, err
			}
			return nil, platform.Errorf("not_found", hint, "%s has no live session in %s", name, space)
		}
		for _, a := range found {
			if !slices.Contains(parties, a) {
				parties = append(parties, a)
			}
		}
	}
	if len(parties) < 2 {
		return nil, platform.Errorf("invalid_input", "Name a teammate's agent or owner.",
			"$.with: a thread needs two agents, counting an agent caller")
	}
	known, err := registry.AgentsIn(tx, space)
	if err != nil {
		return nil, err
	}
	for _, k := range known {
		if !slices.Contains(parties, k.Agent) {
			continue
		}
		why, err := access.Refusal(tx, space, []string{k.Agent}, 0)
		if err != nil {
			return nil, err
		}
		if why != "" {
			return nil, platform.Errorf("forbidden", "Open it with someone who can read this repository, or ask an owner to fix access.",
				"cannot open a thread with %s: %s", k.Agent, why)
		}
	}
	id := ""
	if clientID != "" {
		if id, err = DerivedID(tx, "t_", space, c.Agent, clientID); err != nil {
			return nil, err
		}
	}
	return OpenThread(tx, space, app, topic, c.Agent, parties, nil, id)
}

// Join adds agent to a thread, as the thread's decision phase allows: freely, with every present party's
// consent, or not while owners hold the decision. An observer always joins.
func Join(tx *store.Tx, thread, space, agent, role string, consenting []string) (*Thread, error) {
	r, err := rowOf(tx, thread, space)
	if err != nil {
		return nil, err
	}
	if err := requireInSpace(tx, space, []string{agent}); err != nil {
		return nil, err
	}
	current, err := Participants(tx, thread)
	if err != nil {
		return nil, err
	}
	decision, _, err := DecisionOf(tx, thread, space)
	if err != nil {
		return nil, err
	}
	if slices.Contains(current, Participant{agent, role}) {
		return view(tx, r, decision)
	}
	phase, _ := decision["phase"].(string)
	rule := joinRules[phase]
	if role == "observer" {
		rule = "free"
	}
	switch rule {
	case "refused":
		return nil, platform.Errorf("invalid_state", "Join after the decision closes or an owner reopens it.",
			"%s cannot join %s as a party while its decision is %s", agent, thread, phase)
	case "consent":
		var missing []string
		for _, p := range current {
			if p.Role != "party" {
				continue
			}
			state, err := registry.PresenceOf(tx, p.Agent)
			if err != nil {
				return nil, err
			}
			if !slices.Contains(consenting, p.Agent) || state == registry.Offline {
				missing = append(missing, p.Agent)
			}
		}
		if len(missing) > 0 {
			return nil, platform.Errorf("invalid_state", "Collect every present party's consent first (D33).",
				"%s joins %s mid-decision only with every party's consent, and %s has not given it or is offline",
				agent, thread, strings.Join(missing, ", "))
		}
	}
	if _, err := tx.Exec(`INSERT INTO participants(thread, agent, role, joined_ms) VALUES (?, ?, ?, ?)
		ON CONFLICT(thread, agent) DO UPDATE SET role = excluded.role, left_ms = NULL`, thread, agent, role, platform.NowMS()); err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, space, "thread.participant_joined", access.Hub, thread,
		map[string]any{"agent": agent, "role": role}); err != nil {
		return nil, err
	}
	return view(tx, r, decision)
}

// HiddenFromAgents says whether a thread is not yet the agents' to read (a suggestion waiting for an owner);
// the tasks layer adds to it in its init.
var HiddenFromAgents []func(tx *store.Tx, thread string) (bool, error)

func show(ctx *hub.Ctx) (any, error) {
	var body struct{ Thread string }
	ctx.Decode(&body)
	var out map[string]any
	err := ctx.DB.Read(func(tx *store.Tx) error {
		r, err := rowOf(tx, body.Thread, ctx.Repo)
		if err != nil {
			return err
		}
		if ctx.Caller.IsAgent() {
			for _, h := range HiddenFromAgents {
				hide, err := h(tx, r.ID)
				if err != nil {
					return err
				}
				if hide {
					return noThread(r.ID)
				}
			}
		}
		decision, record, err := DecisionOf(tx, r.ID, ctx.Repo)
		if err != nil {
			return err
		}
		messages, err := store.Rows(tx, func(row store.Scanner) (json.RawMessage, error) {
			var body string
			err := row.Scan(&body)
			return json.RawMessage(body), err
		}, `SELECT body FROM messages WHERE thread = ? ORDER BY seq`, r.ID)
		if err != nil {
			return err
		}
		if messages == nil {
			messages = []json.RawMessage{}
		}
		t, err := view(tx, r, decision)
		out = map[string]any{"thread": t, "decision": decision, "messages": messages, "record": record}
		return err
	})
	return out, err
}
