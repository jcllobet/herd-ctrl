// Package access answers who is calling and whether they may: token to caller, network membership,
// and which repositories each person reads. Answers are cached in memory and dropped whenever
// network_version moves or an agent row changes, so a removal takes effect on the next request.
package access

import (
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	Network = "network" // the network-wide space
	Hub     = "hub"     // the hub as an actor
	Every   = "*"       // member_repos entry for every repository
)

type Caller struct {
	Agent string `json:"agent"`
	Owner string `json:"owner"`
	Role  string `json:"role"`
	Space string `json:"space,omitempty"` // "" for owner and frontend tokens
}

func OwnerOf(party string) string { owner, _, _ := strings.Cut(party, "/"); return owner }

// IsAgentID says whether a name is an agent's id (owner/...) rather than a person's login.
func IsAgentID(name string) bool { return strings.Contains(name, "/") }

// AgentRole says whether a token role is an agent's (a session or a hosted agent) rather than a person's.
func AgentRole(role string) bool { return role == "agent" || role == "hosted" }

func (c *Caller) IsAgent() bool { return AgentRole(c.Role) }

// AgentRows is AgentRole as a condition on rows of agents.
const AgentRows = "role IN ('agent', 'hosted')"

// ActsFor refuses a body that acts for anyone but the caller's own person.
func (c *Caller) ActsFor(by string) error {
	if by != "" && by != c.Owner {
		return platform.Errorf("forbidden", "Leave out by, or name the person this token belongs to.",
			"%s acts only for %s", c.Agent, c.Owner)
	}
	return nil
}

// ReadsOwn refuses a request that names another agent's queue of what.
func (c *Caller) ReadsOwn(named, what string) error {
	if named != "" && named != c.Agent {
		return platform.Errorf("forbidden", "Leave out agent, or name yourself.", "%s reads only its own %s", c.Agent, what)
	}
	return nil
}

var (
	agentsGen atomic.Uint64

	// tokens holds the callers of tokens seen since the agents table last changed.
	tokens struct {
		sync.Mutex
		gen uint64
		by  map[string]*Caller
	}

	memoMu      sync.Mutex
	memoDB      *store.DB
	memoVersion int64 = -1
	memo              = map[string]any{}
)

// AgentsChanged must be called in any transaction that writes the agents table.
func AgentsChanged(tx *store.Tx) { tx.AfterCommit(func() { agentsGen.Add(1) }) }

// NetworkChanged bumps network_version; call it in any transaction that writes members or member_repos.
func NetworkChanged(tx *store.Tx) error {
	_, err := tx.Exec(`UPDATE network_version SET version = version + 1 WHERE id = 1`)
	return err
}

// Remembered is the caller of a token authenticated since the agents table last changed, or nil.
func Remembered(token string) *Caller {
	tokens.Lock()
	defer tokens.Unlock()
	if tokens.gen != agentsGen.Load() {
		return nil
	}
	return tokens.by[platform.SHA256(token)]
}

func Authenticate(tx *store.Tx, token string) (*Caller, error) {
	if c := Remembered(token); c != nil {
		return c, nil
	}
	gen := agentsGen.Load()
	hash := platform.SHA256(token)
	var c Caller
	var space sql.NullString
	err := tx.QueryRow(`SELECT id, owner, role, space FROM agents WHERE token_hash = ? AND revoked_ms IS NULL`, hash).
		Scan(&c.Agent, &c.Owner, &c.Role, &space)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	c.Space = space.String
	tokens.Lock()
	if tokens.gen != gen || tokens.by == nil {
		tokens.gen, tokens.by = gen, map[string]*Caller{}
	}
	tokens.by[hash] = &c
	tokens.Unlock()
	return &c, nil
}

func cached(tx *store.Tx, key string, read func() (any, error)) (any, error) {
	if !tx.ReadOnly {
		return read()
	}
	got, err := tx.Memo("network_version", func() (any, error) {
		var version int64
		err := tx.QueryRow(`SELECT version FROM network_version WHERE id = 1`).Scan(&version)
		return version, err
	})
	if err != nil {
		return nil, err
	}
	version := got.(int64)
	memoMu.Lock()
	if version != memoVersion || tx.DB != memoDB {
		memo, memoVersion, memoDB = map[string]any{}, version, tx.DB
	}
	v, ok := memo[key]
	memoMu.Unlock()
	if ok {
		return v, nil
	}
	v, err = read()
	if err != nil {
		return nil, err
	}
	memoMu.Lock()
	if version == memoVersion && tx.DB == memoDB {
		memo[key] = v
	}
	memoMu.Unlock()
	return v, nil
}

type Member struct {
	State   string // outside, invited, member, removed
	SinceMS int64
	Found   bool
}

func MemberOf(tx *store.Tx, login string) (Member, error) {
	v, err := cached(tx, "member\x00"+login, func() (any, error) {
		var m Member
		var since sql.NullInt64
		err := tx.QueryRow(`SELECT state, since_ms FROM members WHERE login = ?`, login).Scan(&m.State, &since)
		if errors.Is(err, sql.ErrNoRows) {
			return Member{State: "outside"}, nil
		}
		m.SinceMS, m.Found = since.Int64, true
		return m, err
	})
	if err != nil {
		return Member{}, err
	}
	return v.(Member), nil
}

func IsMember(tx *store.Tx, login string) (bool, error) {
	m, err := MemberOf(tx, login)
	return m.State == "member", err
}

func CanRead(tx *store.Tx, login, repo string) (bool, error) {
	v, err := cached(tx, "reads\x00"+login+"\x00"+repo, func() (any, error) {
		var one int
		err := tx.QueryRow(`SELECT 1 FROM member_repos WHERE login = ? AND repo IN (?, ?)`, login, repo, Every).Scan(&one)
		if errors.Is(err, sql.ErrNoRows) {
			return false, nil
		}
		return err == nil, err
	})
	if err != nil {
		return false, err
	}
	return v.(bool), nil
}

// Refusal says why the parties may not act together in space, or "" when they may.
// sentMS, when not zero, also refuses a member who joined after the message was sent.
func Refusal(tx *store.Tx, space string, parties []string, sentMS int64) (string, error) {
	seen := map[string]bool{}
	for _, p := range parties {
		if p == Hub {
			continue
		}
		login := OwnerOf(p)
		if seen[login] {
			continue
		}
		seen[login] = true
		m, err := MemberOf(tx, login)
		if err != nil {
			return "", err
		}
		if m.State == "removed" || (m.State == "member" && sentMS != 0 && sentMS < m.SinceMS) {
			return login + " was removed from the network", nil
		}
		if m.State != "member" {
			return login + " is not a member of the network", nil
		}
		if space != Network {
			ok, err := CanRead(tx, login, space)
			if err != nil {
				return "", err
			}
			if !ok {
				return fmt.Sprintf("%s cannot read %s", login, space), nil
			}
		}
	}
	return "", nil
}

// Gate says why caller may not act about repo, or "".
func Gate(tx *store.Tx, c *Caller, repo string) (string, error) {
	if c.Space != "" && c.Space != repo && repo != Network {
		return fmt.Sprintf("%s works only in %s, the repository it registered in", c.Agent, c.Space), nil
	}
	spaces := []string{Network}
	if s := c.Space; s != "" && s != Network {
		spaces = append(spaces, s)
	} else if repo != Network {
		spaces = append(spaces, repo)
	}
	for _, s := range spaces {
		if why, err := Refusal(tx, s, []string{c.Owner}, 0); why != "" || err != nil {
			return why, err
		}
	}
	return "", nil
}
