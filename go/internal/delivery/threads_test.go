package delivery

import (
	"reflect"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const space = "github.com/jcllobet/pastor-ai"

type threadsCase struct{ *hubtest.Case }

func newThreads(t *testing.T) *threadsCase {
	c := &threadsCase{startCase(t)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	c.Join("jan/claude-code#2", space, "", false)
	c.Join("jan/codex#3", space, "", true)
	c.Join("jesus/grok", space, "hosted_agent", true)
	return c
}

func (c *threadsCase) opened() string {
	c.T.Helper()
	var t *Thread
	c.Write(func(tx *store.Tx) (err error) {
		t, err = OpenWith(tx, &access.Caller{Agent: jesus, Owner: "jesus", Role: "agent", Space: space}, space, "chat",
			"refunds test db", []string{jan}, "")
		return
	})
	return t.ID
}

// decided makes thread's decision stand in phase, as the decisions layer reports it.
func (c *threadsCase) decided(thread, phase string) {
	was := DecisionOf
	c.T.Cleanup(func() { DecisionOf = was })
	DecisionOf = func(tx *store.Tx, id, space string) (map[string]any, map[string]any, error) {
		if id == thread {
			return M{"id": "d_" + phase, "phase": phase}, nil, nil
		}
		return was(tx, id, space)
	}
}

func (c *threadsCase) join(thread, agent, role string, consenting ...string) (*Thread, error) {
	var t *Thread
	err := c.DB.Write(func(tx *store.Tx) (err error) { t, err = Join(tx, thread, space, agent, role, consenting); return })
	return t, err
}

func code(err error) string {
	if pe, ok := err.(*platform.Error); ok {
		return pe.Code
	}
	return ""
}

func TestShowReturnsTheThreadWithNoDecisionRecordOrMessagesUntilAnyAreRecorded(t *testing.T) {
	c := newThreads(t)
	thread := c.opened()
	parties := []any{M{"agent": jesus, "role": "party"}, M{"agent": jan, "role": "party"}}
	for _, token := range []string{c.Tokens[jan], c.Owner["jesus"], c.Frontend["jan"]} {
		status, shown := c.Post("/v1/threads/show", M{"thread": thread}, token)
		view := shown["thread"].(M)
		hubtest.Eq(t, []any{status, view["id"], view["app"], view["decision"], view["participants"], shown["decision"], shown["messages"],
			shown["record"]}, []any{200, thread, "chat", nil, parties, nil, []any{}, nil})
	}
}

func TestAThreadWithoutADecisionTakesANewPartyOnce(t *testing.T) {
	c := newThreads(t)
	thread := c.opened()
	joined, err := c.join(thread, "jesus/grok", "party")
	if err != nil {
		t.Fatal(err)
	}
	hubtest.Eq(t, joined.Participants[len(joined.Participants)-1], Participant{"jesus/grok", "party"})
	c.join(thread, "jesus/grok", "party")
	got := c.Events("thread.participant_joined")
	hubtest.Eq(t, []any{len(got), got[0].Actor, got[0].Thread, got[0].Data}, []any{1, "hub", thread, M{"agent": "jesus/grok", "role": "party"}})
}

func TestAPartyJoinsADecisionBeingResolvedOnlyWithEveryPresentPartysConsent(t *testing.T) {
	c := newThreads(t)
	thread := c.opened()
	c.decided(thread, "resolving")
	if _, err := c.join(thread, "jesus/grok", "party"); code(err) != "invalid_state" {
		t.Fatal(err)
	}
	_, err := c.join(thread, "jesus/grok", "party", jesus)
	if code(err) != "invalid_state" || !strings.Contains(err.Error(), jan) {
		t.Fatal(err)
	}
	c.As(jan).OK("/v1/agents/signal", M{"signal": "session_end"})
	if _, err := c.join(thread, "jesus/grok", "party", jesus, jan); code(err) != "invalid_state" {
		t.Fatal(err)
	}
	c.As(jan).OK("/v1/agents/signal", M{"signal": "session_start"})
	joined, err := c.join(thread, "jesus/grok", "party", jesus, jan)
	if err != nil || *joined.Decision != "d_resolving" {
		t.Fatal(err, joined)
	}
}

func TestNoPartyJoinsWhileOwnersHoldTheDecisionButAnObserverMay(t *testing.T) {
	c := newThreads(t)
	for _, phase := range []string{"escalated", "agreed", "vetoed"} {
		thread := c.opened()
		c.decided(thread, phase)
		if _, err := c.join(thread, "jesus/grok", "party", jesus, jan); code(err) != "invalid_state" {
			t.Fatal(phase, err)
		}
		joined, err := c.join(thread, "jesus/grok", "observer")
		if err != nil || !hasParticipant(joined, Participant{"jesus/grok", "observer"}) {
			t.Fatal(phase, err)
		}
	}
}

func TestAPartyJoinsFreelyBeforeThePartiesResolveAndAfterTheDecisionEnds(t *testing.T) {
	c := newThreads(t)
	for _, phase := range []string{"open", "context", "closed", "timed_out"} {
		thread := c.opened()
		c.decided(thread, phase)
		joined, err := c.join(thread, "jesus/grok", "party")
		if err != nil || !hasParticipant(joined, Participant{"jesus/grok", "party"}) {
			t.Fatal(phase, err)
		}
	}
}

func TestOnlyAnAgentOfTheThreadsSpaceJoins(t *testing.T) {
	c := newThreads(t)
	thread := c.opened()
	if _, err := c.join(thread, "jan/codex#9", "party"); code(err) != "not_found" {
		t.Fatal(err)
	}
	if _, err := c.join("t_unknown", "jesus/grok", "party"); code(err) != "not_found" {
		t.Fatal(err)
	}
}

func hasParticipant(t *Thread, p Participant) bool {
	for _, q := range t.Participants {
		if reflect.DeepEqual(q, p) {
			return true
		}
	}
	return false
}
