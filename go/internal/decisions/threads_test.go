package decisions

import (
	"encoding/json"
	"maps"
	"sort"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
)

func newOpening(t *testing.T) *table {
	c := newTable(t)
	c.Join("jan/codex#3", space, "", true)
	c.Join("jan/claude-code#2", space, "", false)
	return c
}

func (c *table) opening(token string, names []string, app string, extra M) (int, M) {
	body := M{"app": app, "topic": "refunds test db", "with": names}
	maps.Copy(body, extra)
	return c.Post("/v1/threads/open", body, token)
}

func TestAnAgentOpensAChatWithATeammatesAgent(t *testing.T) {
	c := newOpening(t)
	status, body := c.opening(c.Tokens[jesus], []string{jan}, "chat", nil)
	if status != 200 || body["decision"] != nil {
		t.Fatal(status, body)
	}
	thread := body["thread"].(M)
	raw, _ := json.Marshal(thread)
	v, _ := contract.Decode(raw)
	if err := contract.Check("thread@1", v); err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(thread["id"].(string), "t_") {
		t.Fatal(thread["id"])
	}
	hubtest.Eq(t, []any{thread["space"], thread["app"], thread["topic"], thread["decision"], thread["participants"]},
		[]any{space, "chat", "refunds test db", nil, []any{M{"agent": jesus, "role": "party"}, M{"agent": jan, "role": "party"}}})
	opened := c.Events("thread.opened")
	hubtest.Eq(t, []any{len(opened), opened[0].Actor, opened[0].Thread, opened[0].Data}, []any{1, jesus, thread["id"], thread})
}

func TestAnOwnerNameStandsForThatOwnersLiveSessionsInTheSpace(t *testing.T) {
	c := newOpening(t)
	_, body := c.opening(c.Tokens[jesus], []string{"jan"}, "chat", nil)
	var agents []string
	for _, p := range body["thread"].(M)["participants"].([]any) {
		agents = append(agents, p.(M)["agent"].(string))
	}
	rest := append([]string{}, agents[1:]...)
	sort.Strings(rest)
	hubtest.Eq(t, []any{agents[0], rest}, []any{jesus, []string{jan, "jan/codex#3"}})
}

func TestAnUnknownOrAbsentTeammateIs404ListingTheAgentsInTheSpace(t *testing.T) {
	c := newOpening(t)
	for _, name := range []string{"jan/claude-code#7", "jan/codex#9", "nobody"} {
		status, body := c.opening(c.Tokens[jesus], []string{name}, "chat", nil)
		hint, _ := body["hint"].(string)
		if status != 404 || !strings.Contains(hint, jan+" (idle)") || !strings.Contains(hint, "jan/claude-code#2 (offline)") {
			t.Fatal(name, status, body)
		}
	}
	for _, a := range []string{jan, "jan/codex#3"} {
		c.As(a).OK("/v1/agents/signal", M{"signal": "session_end"})
	}
	status, body := c.opening(c.Tokens[jesus], []string{"jan"}, "chat", nil)
	hubtest.Eq(t, []any{status, body["message"]}, []any{404, "jan has no live session in " + space})
	hubtest.Eq(t, c.Scalar(`SELECT count(*) FROM threads`), int64(0))
}

func TestAnOwnerOpensAThreadBetweenAgentsWithoutJoiningIt(t *testing.T) {
	c := newOpening(t)
	status, body := c.opening(c.Owner["jesus"], []string{jesus, "jan"}, "chat", nil)
	if status != 200 {
		t.Fatal(status, body)
	}
	var agents []string
	for _, p := range body["thread"].(M)["participants"].([]any) {
		agents = append(agents, p.(M)["agent"].(string))
	}
	sort.Strings(agents)
	hubtest.Eq(t, agents, []string{jan, "jan/codex#3", jesus})
	hubtest.Eq(t, c.Events("thread.opened")[0].Actor, "jesus")
	status, body = c.opening(c.Owner["jesus"], []string{"jan"}, "chat", nil)
	hubtest.Eq(t, []any{status, body["error"]}, []any{400, "invalid_input"})
}

func TestAThreadNeedsTwoAgentsAndAChatHasNoMode(t *testing.T) {
	c := newOpening(t)
	if _, body := c.opening(c.Tokens[jesus], []string{jesus}, "chat", nil); body["error"] != "invalid_input" {
		t.Fatal(body)
	}
	if _, body := c.opening(c.Owner["jan"], []string{jan}, "chat", nil); body["error"] != "invalid_input" {
		t.Fatal(body)
	}
	status, body := c.opening(c.Tokens[jesus], []string{jan}, "chat", M{"mode": "debate"})
	if status != 400 || !strings.Contains(body["message"].(string), "$.mode") {
		t.Fatal(status, body)
	}
	hubtest.Eq(t, c.Scalar(`SELECT count(*) FROM threads`), int64(0))
}
