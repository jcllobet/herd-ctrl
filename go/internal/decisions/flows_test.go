package decisions

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// Ports of test_flow_negotiate and test_flow_discuss.

var twoSteps = []step{{jesus, "add reason to refund options"}, {jan, "switch callers to options"}}

func (c *table) streamTypes(thread, until string) []string {
	c.T.Helper()
	s := c.Stream(c.Frontend["jan"], "", space)
	var seen []string
	for !slices.Contains(seen, until) {
		e := s.NextEvent(c.T, 2*time.Second)
		if e.Thread == thread && (strings.HasPrefix(e.Type, "decision.") || e.Type == "owner.decision") {
			seen = append(seen, e.Type)
		}
	}
	return seen
}

func TestPeersAgreeAndBothFrontendsReadTheRecord(t *testing.T) {
	c := newTable(t)
	thread, d := c.open(nil, "", "", nil)
	hubtest.Eq(t, []any{d["phase"], d["mode"]}, []any{"open", "peers"})
	c.agreed(thread, jesus, jan, twoSteps...)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "agreed")
	shown := c.recorded(thread)
	hubtest.Eq(t, c.streamTypes(thread, "decision.closed"), []string{"decision.opened", "decision.act", "decision.act", "decision.act",
		"decision.act", "decision.made", "decision.closed"})
	hubtest.Eq(t, shown["decision"].(M)["phase"], "closed")
	hubtest.Eq(t, shown["record"].(M)["plan"], asJSON(plan(twoSteps...)["value"].(M)["steps"]))
	hubtest.Eq(t, shown["record"].(M)["decided_by"], "parties")
	var acts [][]any
	for _, e := range c.events("decision.act", thread) {
		acts = append(acts, []any{e.Actor, e.Data["act"]})
	}
	hubtest.Eq(t, acts, [][]any{{jesus, "share_context"}, {jan, "share_context"}, {jesus, "propose"}, {jan, "accept"}})
	hubtest.Eq(t, c.events("decision.act", thread)[2].Data["data"], asJSON([]M{plan(twoSteps...)}))
}

func TestADeadlineWithEveryonePresentEscalatesAndAnOwnerDecides(t *testing.T) {
	c := newTable(t)
	thread, d := c.open(nil, "", "", nil)
	c.shared(thread)
	c.ok(jesus, "propose", thread, planned(step{jesus, "keep refund() as is"}))
	c.Clock.Advance(600_000)
	for _, a := range []string{jesus, jan} {
		c.As(a).OK("/v1/agents/signal", M{"signal": "heartbeat"})
	}
	c.Tick(0)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "escalated")
	status, body := c.owner("jan", d["id"].(string), "decide", plan(step{jan, "switch callers first"})["value"])
	hubtest.Eq(t, []any{status, body["phase"]}, []any{200, "agreed"})
	owned := c.events("owner.decision", thread)
	hubtest.Eq(t, owned[len(owned)-1].Data, M{"decision": d["id"], "owner": "jan", "choice": "decide"})
	record := c.recorded(thread)["record"].(M)
	hubtest.Eq(t, []any{record["decided_by"], record["provisional"], record["plan"].([]any)[0].(M)["does"]}, []any{"owners", false, "switch callers first"})
}

func TestOwnersSilentForThirtyMinutesLetTheRuleDecideProvisionally(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	c.ok(jan, "propose", thread, planned(step{jan, "switch callers first"}))
	hubtest.Eq(t, c.ok(jesus, "escalate", thread, nil)["phase"], "escalated")
	c.Tick(1_799_000)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "escalated")
	c.Tick(1_000)
	record := c.recorded(thread)["record"].(M)
	hubtest.Eq(t, []any{record["decided_by"], record["provisional"], record["plan"].([]any)[0].(M)["does"]}, []any{"rule", true, "switch callers first"})
}

func TestAnOwnerVetoesReopensOnceToContextAndASecondVetoClosesItUnrecorded(t *testing.T) {
	c := newTable(t)
	thread, d := c.open(nil, "", "", nil)
	id := d["id"].(string)
	c.agreed(thread, jesus, jan)
	_, vetoed := c.owner("jan", id, "veto", nil)
	hubtest.Eq(t, vetoed["phase"], "vetoed")
	_, reopened := c.owner("jesus", id, "reopen", nil)
	hubtest.Eq(t, []any{reopened["phase"], reopened["vetoes"], reopened["quota_used"]}, []any{"context", 1.0, M{}})
	c.refuses(409, "invalid_state").of(c.act(jesus, "propose", thread, planned(step{jesus, "again"})))
	c.agreed(thread, jesus, jan)
	_, again := c.owner("jan", id, "veto", nil)
	hubtest.Eq(t, again["vetoes"], 2.0)
	c.refuses(409, "invalid_state").of(c.owner("jesus", id, "reopen", nil))
	shown := c.recorded(thread)
	hubtest.Eq(t, []any{shown["decision"].(M)["phase"], shown["record"]}, []any{"closed", nil})
	var kinds []string
	for _, e := range c.events("", thread) {
		if e.Type != "decision.act" {
			kinds = append(kinds, e.Type)
		}
	}
	hubtest.Eq(t, kinds, []string{"decision.opened", "owner.decision", "decision.vetoed", "owner.decision", "decision.reopened",
		"owner.decision", "decision.vetoed", "decision.closed"})
}

func TestADebateWhereNobodyConcedesEscalatesAfterTheLastRound(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", M{"mode": "debate"})
	c.shared(thread)
	for _, a := range []string{jesus, jan, jesus, jan} {
		c.ok(a, "argue", thread, planned(step{a, a + "'s way"}))
	}
	c.refuses(409, "invalid_state").of(c.act(jesus, "argue", thread, planned(step{jesus, "a third time"})))
	c.Tick(0)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "escalated")
}

func TestFirstComeTheControllerAnswersTheSuggestionThenDecides(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", M{"mode": "first_come"})
	c.shared(thread)
	c.ok(jan, "suggest", thread, planned(step{jan, "switch callers first"}))
	c.refuses(409, "invalid_state").of(c.act(jesus, "decide", thread, nil))
	c.ok(jesus, "reject", thread, nil)
	c.ok(jesus, "decide", thread, planned(step{jesus, "add reason first"}))
	record := c.recorded(thread)["record"].(M)
	hubtest.Eq(t, []any{record["decided_by"], record["plan"].([]any)[0].(M)["does"]}, []any{"controller", "add reason first"})
}

func TestAHostedAgentJoinsMidDecisionWithEveryPartysConsentAndMustAcceptToo(t *testing.T) {
	c := newTable(t)
	c.JoinCard(M{"agent": grok, "space": space, "kind": "hosted_agent",
		"reach": M{"inbound": []string{"webhook"}, "typical_reply_s": 60}}, true)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	c.ok(jesus, "propose", thread, planned(step{jesus, "add reason first"}))
	err := c.DB.Write(func(tx *store.Tx) error {
		_, err := join(tx, thread, space, grok, "party", []string{jesus})
		return err
	})
	hubtest.Eq(t, err.(*platform.Error).Code, "invalid_state")
	c.Write(func(tx *store.Tx) error {
		_, err := join(tx, thread, space, grok, "party", []string{jesus, jan})
		return err
	})
	all := c.events("", thread)
	hubtest.Eq(t, all[len(all)-1].Type, "decision.reopened")
	rejoined := c.show(thread)["decision"].(M)
	hubtest.Eq(t, []any{rejoined["phase"], rejoined["quota_used"], rejoined["standing"]}, []any{"context", M{}, []any{jesus, jan, grok}})
	hubtest.Eq(t, c.ok(grok, "share_context", thread, nil)["phase"], "resolving")
	c.ok(jan, "propose", thread, planned(step{jan, "switch callers first"}))
	c.ok(jesus, "accept", thread, nil)
	hubtest.Eq(t, c.ok(grok, "accept", thread, nil)["phase"], "agreed")
}

func TestPastorDiscussOpensAThreadWithBothAgentsAndItsDecision(t *testing.T) {
	c := newTable(t)
	out := c.As(jesus).OK("/v1/threads/open", M{"app": "discuss", "topic": "refund API", "with": []string{"jan"}})
	thread, d := out["thread"].(M), out["decision"].(M)
	raw, _ := json.Marshal(d)
	if err := contract.Parse("decision@1", raw, nil); err != nil {
		t.Fatal(err)
	}
	var who []any
	for _, p := range thread["participants"].([]any) {
		who = append(who, p.(M)["agent"])
	}
	hubtest.Eq(t, who, []any{jesus, jan})
	hubtest.Eq(t, []any{thread["decision"], d["thread"], d["question"]}, []any{d["id"], thread["id"], "refund API"})
	hubtest.Eq(t, []any{d["phase"], d["mode"], d["mode_set_by"], d["controller"]}, []any{"open", "peers", "default", nil})
	opened := c.events("decision.opened", thread["id"].(string))
	hubtest.Eq(t, []any{len(opened), opened[0].Actor, M(opened[0].Data)}, []any{1, "hub", d})
	hubtest.Eq(t, c.As(jan).OK("/v1/threads/show", M{"thread": thread["id"]})["decision"], d)
}

func TestTheModeRecordsWhoChoseIt(t *testing.T) {
	c := newTable(t)
	_, byAgent := c.open(nil, "", "", M{"mode": "debate"})
	_, byOwner := c.open([]string{jesus, "jan"}, "jesus", "", M{"mode": "first_come"})
	hubtest.Eq(t, []any{byAgent["mode"], byAgent["mode_set_by"]}, []any{"debate", "parties"})
	hubtest.Eq(t, []any{byOwner["mode"], byOwner["mode_set_by"], byOwner["controller"]}, []any{"first_come", "owners", jesus})
}

func TestAnUnknownTeammateIs404WithTheKnownAgentsListed(t *testing.T) {
	c := newTable(t)
	body := c.refuses(404, "not_found").of(c.As(jesus).Post("/v1/threads/open", M{"app": "discuss", "topic": "refund API",
		"with": []string{"ana/codex#1"}}))
	if !strings.Contains(body["hint"].(string), jan+" (idle)") {
		t.Fatal(body)
	}
	hubtest.Eq(t, len(c.events("decision.opened", "")), 0)
}

func TestAnOfflineTeammateLetsTheThreadWaitUntilTheDeadlineTimesItOutForBothOwners(t *testing.T) {
	c := newTable(t)
	c.As(jan).OK("/v1/agents/signal", M{"signal": "session_end"})
	thread, _ := c.open(nil, "", "", nil)
	c.ok(jesus, "share_context", thread, nil)
	c.Clock.Advance(599_000)
	c.As(jesus).OK("/v1/agents/signal", M{"signal": "heartbeat"})
	c.Tick(0)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "context")
	c.Tick(1_000)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "timed_out")
	for _, owner := range []string{"jesus", "jan"} {
		s := c.Stream(c.Frontend[owner], "", space)
		for e := s.NextEvent(t, 2*time.Second); e.Type != "decision.timed_out"; e = s.NextEvent(t, 2*time.Second) {
		}
	}
}

func TestAChatThreadHasNoDecision(t *testing.T) {
	c := newTable(t)
	out := c.As(jesus).OK("/v1/threads/open", M{"app": "chat", "topic": "refunds test db", "with": []string{jan}})
	hubtest.Eq(t, []any{out["decision"], out["thread"].(M)["decision"]}, []any{nil, nil})
	hubtest.Eq(t, len(c.events("decision.opened", "")), 0)
}
