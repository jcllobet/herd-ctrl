package hubtest

import (
	"reflect"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// Case is the reference's HubCase: a hub on a fake clock, and the token of every agent the test joined.
type Case struct {
	*Hub
	Clock  platform.FakeClock
	Tokens map[string]string
}

// NewCase pins the clock at startMS, then starts the hub as Start does.
func NewCase(t *testing.T, startMS int64, owners []string, register ...func(*hub.Hub)) *Case {
	clock := Clock(t, startMS)
	return &Case{Hub: Start(t, owners, register...), Clock: clock, Tokens: map[string]string{}}
}

// Join registers agent for its owner in space as kind (demo and local_harness when empty) and, when online,
// brings it up: a session start, or a healthy webhook for a hosted agent.
func (c *Case) Join(agent, space, kind string, online bool) string {
	c.T.Helper()
	if space == "" {
		space = "demo"
	}
	if kind == "" {
		kind = "local_harness"
	}
	return c.JoinCard(M{"agent": agent, "space": space, "kind": kind}, online)
}

// JoinCard is Join with a whole agent card, for fields such as reach; the owner comes from the agent's id.
func (c *Case) JoinCard(card M, online bool) string {
	c.T.Helper()
	agent := card["agent"].(string)
	owner := access.OwnerOf(agent)
	card["owner"] = owner
	c.Tokens[agent] = c.OK("/v1/agents/register", card, c.Owner[owner])["token"].(string)
	if online {
		signal := "session_start"
		if card["kind"] == "hosted_agent" {
			signal = "webhook_healthy"
		}
		c.Signal(agent, signal)
	}
	return c.Tokens[agent]
}

// Signal records a presence signal of signal@1 for agent, as its harness or the webhook checks would.
func (c *Case) Signal(agent, signal string) {
	c.T.Helper()
	c.Write(func(tx *store.Tx) error { _, err := registry.RecordSignal(tx, agent, signal); return err })
}

// Agent makes requests with one joined agent's token.
type Agent struct {
	h     *Hub
	token string
}

func (c *Case) As(agent string) Agent {
	c.T.Helper()
	token, ok := c.Tokens[agent]
	if !ok {
		c.T.Fatalf("%s never joined", agent)
	}
	return Agent{c.Hub, token}
}

func (a Agent) Post(path string, body any) (int, M) {
	a.h.T.Helper()
	return a.h.Post(path, body, a.token)
}

func (a Agent) OK(path string, body any) M {
	a.h.T.Helper()
	return a.h.OK(path, body, a.token)
}

// Envelope is an envelope@1 that says text, with a new id; extra adds or replaces fields.
func Envelope(from string, to []M, text string, extra M) M {
	e := M{"id": platform.NewID(""), "from": from, "to": to, "act": "say", "text": text}
	for k, v := range extra {
		e[k] = v
	}
	return e
}

// Send posts Envelope(from, to, text, extra) as from and answers the stored message with its receipts.
func (c *Case) Send(from string, to []M, text string, extra M) M {
	c.T.Helper()
	return c.As(from).OK("/v1/send", Envelope(from, to, text, extra))
}

// Inbox posts body (nothing when nil) to /v1/inbox as agent and answers the messages.
func (c *Case) Inbox(agent string, body M) []M {
	c.T.Helper()
	if body == nil {
		body = M{}
	}
	var out []M
	for _, m := range c.As(agent).OK("/v1/inbox", body)["messages"].([]any) {
		out = append(out, m.(M))
	}
	return out
}

// Tick moves the clock on by ms, then runs every tick of the hub once.
func (c *Case) Tick(ms int64) {
	c.Clock.Advance(ms)
	c.Hub.Tick()
}

func Eq(t testing.TB, got, want any) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("\n got %#v\nwant %#v", got, want)
	}
}
