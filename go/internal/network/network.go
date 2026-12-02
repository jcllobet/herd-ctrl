// Package network is the hub component for membership: who is in the network, which repositories each
// person reads, and what reaching another party requires.
package network

import (
	"database/sql"
	"errors"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const inviteMS = 7 * 24 * 60 * 60 * 1000

var member = chart.Load("member")

// OnAccessLost hears that login lost a repository or the network, inside the transaction that took it, so
// the components above network (which add to it in their init) drop what login may no longer have.
var OnAccessLost []func(tx *store.Tx, login string) error

func lost(tx *store.Tx, login string) error {
	for _, f := range OnAccessLost {
		if err := f(tx, login); err != nil {
			return err
		}
	}
	return nil
}

func normalLogin(value string) (string, error) {
	login := strings.ToLower(strings.TrimSpace(value))
	if !platform.ValidOwner(login) {
		return "", platform.Errorf("invalid_input",
			"Send a GitHub login of lowercase letters, digits, - or _, at most 32 long, other than hub.",
			"$.login: '%s' is not a login", value)
	}
	return login, nil
}

func move(tx *store.Tx, login, event, actor string, expiresMS *int64) (string, error) {
	m, err := access.MemberOf(tx, login)
	if err != nil {
		return "", err
	}
	state := m.State
	moved, ok := member.Take(state, event)
	if !ok {
		return "", platform.Errorf("invalid_state", "Read GET /v1/network for each person's state.",
			"%s is %s, and %s does not apply", login, state, strings.ToLower(event))
	}
	now := platform.NowMS()
	var invitedBy, since any
	if event == "INVITE" {
		invitedBy = actor
	}
	if moved == "member" {
		since = now
	}
	if _, err := tx.Exec(`INSERT INTO members(login, state, invited_by, expires_ms, since_ms, updated_ms)
		VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET state = excluded.state,
		invited_by = coalesce(excluded.invited_by, members.invited_by), expires_ms = excluded.expires_ms,
		since_ms = excluded.since_ms, updated_ms = excluded.updated_ms`,
		login, moved, invitedBy, expiresMS, since, now); err != nil {
		return "", err
	}
	if err := access.NetworkChanged(tx); err != nil {
		return "", err
	}
	platform.Log("network.moved", "login", login, "was", state, "state", moved, "actor", actor)
	return moved, nil
}

func Invite(tx *store.Tx, by, value string) (map[string]any, error) {
	login, err := normalLogin(value)
	if err != nil {
		return nil, err
	}
	expires := platform.NowMS() + inviteMS
	state, err := move(tx, login, "INVITE", by, &expires)
	if err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, access.Network, "network.invited", by, "",
		map[string]any{"login": login, "state": state, "by": by, "expires_ms": expires}); err != nil {
		return nil, err
	}
	return map[string]any{"login": login, "state": state, "expires_ms": expires}, nil
}

// Join takes an open invite and gives the person an owner token.
func Join(tx *store.Tx, value, actor string) (map[string]any, error) {
	login, err := normalLogin(value)
	if err != nil {
		return nil, err
	}
	var state string
	var expires sql.NullInt64
	err = tx.QueryRow(`SELECT state, expires_ms FROM members WHERE login = ?`, login).Scan(&state, &expires)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	if state != "invited" || expires.Int64 <= platform.NowMS() {
		return nil, platform.Errorf("forbidden", "Ask a member to invite this GitHub login; an invite lasts 7 days.",
			"%s has no open invite to this network", login)
	}
	if state, err = move(tx, login, "ACCEPT", actor, nil); err != nil {
		return nil, err
	}
	token, err := registry.RegisterAgent(tx, map[string]any{"agent": login, "owner": login, "kind": "human", "name": login}, "owner", "")
	if err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, access.Network, "network.joined", actor, "", map[string]any{"login": login, "state": state}); err != nil {
		return nil, err
	}
	return map[string]any{"login": login, "state": state, "token": token}, nil
}

// Remove ends a membership: every token of the person is revoked and what they could reach is dropped.
func Remove(tx *store.Tx, by, value string) (map[string]any, error) {
	login, err := normalLogin(value)
	if err != nil {
		return nil, err
	}
	var others int
	if err := tx.QueryRow(`SELECT count(*) FROM members WHERE state = 'member' AND login <> ?`, login).Scan(&others); err != nil {
		return nil, err
	}
	if in, err := access.IsMember(tx, login); err != nil {
		return nil, err
	} else if in && others == 0 {
		return nil, platform.Errorf("invalid_state", "Invite someone else first; a network keeps at least one member.",
			"%s is the last member of the network", login)
	}
	state, err := move(tx, login, "REMOVE", by, nil)
	if err != nil {
		return nil, err
	}
	agents, err := registry.Revoke(tx, login)
	if err != nil {
		return nil, err
	}
	if agents == nil {
		agents = []string{}
	}
	if _, err := tx.Exec(`DELETE FROM member_repos WHERE login = ?`, login); err != nil {
		return nil, err
	}
	if err := lost(tx, login); err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, access.Network, "network.removed", by, "",
		map[string]any{"login": login, "state": state, "by": by, "agents": agents}); err != nil {
		return nil, err
	}
	return map[string]any{"login": login, "state": state, "agents": agents}, nil
}

func SetRepos(tx *store.Tx, value string, repos []string, actor string) (map[string]any, error) {
	login, err := normalLogin(value)
	if err != nil {
		return nil, err
	}
	m, err := access.MemberOf(tx, login)
	if err != nil {
		return nil, err
	}
	if state := m.State; state != "invited" && state != "member" {
		return nil, platform.Errorf("invalid_state", "Post access for a person who is invited or a member.",
			"%s is %s, so it has no repository access to set", login, state)
	}
	set := map[string]bool{}
	for _, r := range repos {
		if r != access.Every {
			r = hub.NormalizeSpace(r)
		}
		if r != "" {
			set[r] = true
		}
	}
	wanted := []string{}
	for r := range set {
		wanted = append(wanted, r)
	}
	sort.Strings(wanted)
	if _, err := tx.Exec(`DELETE FROM member_repos WHERE login = ?`, login); err != nil {
		return nil, err
	}
	for _, r := range wanted {
		if _, err := tx.Exec(`INSERT INTO member_repos(login, repo) VALUES (?, ?)`, login, r); err != nil {
			return nil, err
		}
	}
	if err := access.NetworkChanged(tx); err != nil {
		return nil, err
	}
	if err := lost(tx, login); err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, access.Network, "network.access", actor, "", map[string]any{"login": login, "repos": wanted}); err != nil {
		return nil, err
	}
	return map[string]any{"login": login, "repos": wanted}, nil
}

// Reach says why sender may not send to name in space: not_found when name has no agent there, forbidden
// when access refuses it. It is nil when the message may go.
func Reach(tx *store.Tx, space, sender, name string, sentMS int64) error {
	in, err := registry.RegisteredIn(tx, name, space)
	if err != nil {
		return err
	}
	if !in {
		missing := name + " has no agents in " + space
		if access.IsAgentID(name) {
			missing = "no agent " + name + " in " + space
		}
		return platform.Errorf("not_found", "Send to an agent registered in your space, or an owner whose agents joined it.", "%s", missing)
	}
	why, err := access.Refusal(tx, space, []string{sender, name}, sentMS)
	if err != nil {
		return err
	}
	if why != "" {
		return platform.Errorf("forbidden", "Send it to someone who can read this repository, or ask an owner to fix access.",
			"not sent to %s: %s", name, why)
	}
	return nil
}

func Reachable(tx *store.Tx, space, sender string, names []string) ([]string, error) {
	seen := map[string]bool{}
	var found []string
	for _, name := range names {
		if seen[name] {
			continue
		}
		seen[name] = true
		err := Reach(tx, space, sender, name, 0)
		var pe *platform.Error
		switch {
		case err == nil:
			found = append(found, name)
		case errors.As(err, &pe):
			platform.Log("network.not_reached", "space", space, "sender", sender, "recipient", name, "error", pe.Message)
		default:
			return nil, err
		}
	}
	return found, nil
}

func listing(tx *store.Tx) ([]map[string]any, error) {
	repos := map[string][]string{}
	rows, err := tx.Query(`SELECT login, repo FROM member_repos ORDER BY login, repo`)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var login, repo string
		if err := rows.Scan(&login, &repo); err != nil {
			rows.Close()
			return nil, err
		}
		repos[login] = append(repos[login], repo)
	}
	rows.Close()
	agents := map[string][]map[string]any{}
	rows, err = tx.Query(`SELECT id, owner, json_extract(card, '$.harness') FROM agents
		WHERE `+access.AgentRows+` AND revoked_ms IS NULL ORDER BY id`)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id, owner string
		var harness sql.NullString
		if err := rows.Scan(&id, &owner, &harness); err != nil {
			rows.Close()
			return nil, err
		}
		agents[owner] = append(agents[owner], map[string]any{"handle": id, "harness": store.Nullable(harness)})
	}
	rows.Close()
	out := []map[string]any{}
	rows, err = tx.Query(`SELECT login, state FROM members ORDER BY login`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var login, state string
		if err := rows.Scan(&login, &state); err != nil {
			return nil, err
		}
		a, r := agents[login], repos[login]
		if a == nil {
			a = []map[string]any{}
		}
		if r == nil {
			r = []string{}
		}
		out = append(out, map[string]any{"login": login, "state": state, "agents": a, "repos": r})
	}
	return out, rows.Err()
}

type loginBody struct{ Login string }

func Register(h *hub.Hub) {
	h.Add("network",
		hub.Route{Method: "POST", Path: "/v1/network/invite", Roles: []string{"owner"}, Scope: hub.Network,
			Schema: "network_login@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b loginBody
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return Invite(tx, ctx.Caller.Owner, b.Login) })
			}},
		hub.Route{Method: "POST", Path: "/v1/network/remove", Roles: []string{"owner"}, Scope: hub.Network,
			Schema: "network_login@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b loginBody
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return Remove(tx, ctx.Caller.Owner, b.Login) })
			}},
		hub.Route{Method: "POST", Path: "/v1/network/join", Roles: []string{"frontend"}, Scope: hub.Network,
			Schema: "network_login@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b loginBody
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return Join(tx, b.Login, ctx.Caller.Agent) })
			}},
		hub.Route{Method: "POST", Path: "/v1/network/access", Roles: []string{"frontend"}, Scope: hub.Network,
			Schema: "network_access@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					Login string
					Repos []string
				}
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return SetRepos(tx, b.Login, b.Repos, ctx.Caller.Agent)
				})
			}},
		hub.Route{Method: "GET", Path: "/v1/network", Roles: []string{"owner", "frontend", "agent", "hosted"},
			Scope: hub.Network, Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) ([]map[string]any, error) { return listing(tx) })
			}},
	)
	h.Hear(hub.Members, "network.invited", "network.joined", "network.removed", "network.access", "network.sharing")
	registerSharing(h)
}
