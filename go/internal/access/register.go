package access

import (
	"crypto/rand"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"errors"

	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

func NewToken() string {
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	return "pst_" + base64.RawURLEncoding.EncodeToString(b)
}

// Register stores an agent card with a token (a new one when token is ""), and returns the token.
// An agent id keeps its kind (person or agent) and the repository it first registered in.
// It reports whether the id is new, so the caller can announce it.
func Register(tx *store.Tx, card map[string]any, role, token string) (string, bool, error) {
	if token == "" {
		token = NewToken()
	}
	id, _ := card["agent"].(string)
	owner, _ := card["owner"].(string)
	space, _ := card["space"].(string)
	isAgent := AgentRole(role)
	var beforeRole string
	var beforeSpace sql.NullString
	err := tx.QueryRow(`SELECT role, space FROM agents WHERE id = ?`, id).Scan(&beforeRole, &beforeSpace)
	isNew := errors.Is(err, sql.ErrNoRows)
	if err != nil && !isNew {
		return "", false, err
	}
	if !isNew {
		if AgentRole(beforeRole) != isAgent {
			return "", false, platform.Errorf("forbidden", "Register the agent under another id.", "%s belongs to a %s token", id, beforeRole)
		}
		if beforeSpace.String != space {
			return "", false, platform.Errorf("invalid_state",
				"An agent id stays in the repository it first registered in; register a new id there.",
				"%s is bound to %s", id, beforeSpace.String)
		}
	}
	raw, _ := json.Marshal(card)
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO agents(id, owner, space, role, card, token_hash, created_ms, updated_ms)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(id) DO UPDATE SET owner = excluded.owner, space = excluded.space, role = excluded.role,
			card = excluded.card, token_hash = excluded.token_hash, updated_ms = excluded.updated_ms, revoked_ms = NULL`,
		id, owner, store.NullIfEmpty(space), role, string(raw), platform.SHA256(token), now, now); err != nil {
		return "", false, err
	}
	AgentsChanged(tx)
	return token, isNew, nil
}

// Found makes login a member who reads every repository, if the network has never seen them.
// It is how the hub's first owners join without an invite.
func Found(tx *store.Tx, login string) error {
	m, err := MemberOf(tx, login)
	if err != nil || m.Found {
		return err
	}
	if _, err := chart.Load("member").Move(m.State, "FOUND"); err != nil {
		return err
	}
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO members(login, state, since_ms, updated_ms) VALUES (?, 'member', ?, ?)`, login, now, now); err != nil {
		return err
	}
	if _, err := tx.Exec(`INSERT INTO member_repos(login, repo) VALUES (?, ?)`, login, Every); err != nil {
		return err
	}
	return NetworkChanged(tx)
}
