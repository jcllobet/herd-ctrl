package negotiator

import (
	"path/filepath"
	"reflect"
	"sort"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// The laptop side of test_flow_negotiate.py and test_negotiator.py's ThroughTheHubTest: two daemons on the real
// hub, each with its negotiator and the stub CLI, settle a decision between their sessions and both owners get
// its record.

type table struct {
	*negotiatorCase
	hub     *laptoptest.Hub
	laptops map[string]*laptoptest.Laptop
	agents  map[string]string
}

func newTable(t *testing.T) *table {
	c := newCase(t)
	t.Setenv("PASTOR_VETO_WINDOW_S", "0")
	hub := laptoptest.Start(t)
	tb := &table{negotiatorCase: c, hub: hub, laptops: map[string]*laptoptest.Laptop{}, agents: map[string]string{}}
	for _, owner := range []string{"jesus", "jan"} {
		home := filepath.Join(c.home, owner)
		l := hub.Laptop(owner, home, daemon.Options{LingerS: 30, Space: "demo"})
		l.D.SetNegotiator(Negotiator{Home: home}.Next)
		sid := "s-" + owner
		l.Hook("/hook/session", M{"session_id": sid, "transcript_path": c.trans, "cwd": c.project, "hook_event_name": "SessionStart"}, "claude-code")
		tb.laptops[owner], tb.agents[owner] = l, l.Agent("claude-code", sid)
	}
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		return hub.Live(tb.agents["jesus"]) && hub.Live(tb.agents["jan"])
	})
	return tb
}

type act struct{ actor, act string }

func (tb *table) settled(thread string) ([]act, hubtest.M, []hubtest.M) {
	tb.t.Helper()
	inThread := func(types ...string) []hubtest.Logged {
		var out []hubtest.Logged
		for _, e := range tb.hub.Events(types...) {
			if e.Thread == thread {
				out = append(out, e)
			}
		}
		return out
	}
	laptoptest.Eventually(tb.t, 60*time.Second, func() bool {
		tb.hub.Tick()
		return len(inThread("report.delivered")) == 2
	})
	var acts []act
	for _, e := range inThread("decision.act") {
		acts = append(acts, act{e.Actor, e.Data["act"].(string)})
	}
	record := inThread("decision.made")[0].Data
	var reports []hubtest.M
	for _, e := range inThread("report.delivered") {
		reports = append(reports, e.Data)
	}
	return acts, record, reports
}

func sorted(acts []act) []act {
	sort.Slice(acts, func(i, j int) bool {
		return acts[i].actor+acts[i].act < acts[j].actor+acts[j].act
	})
	return acts
}

func planAgents(record hubtest.M) []any {
	var out []any
	for _, s := range record["plan"].([]any) {
		out = append(out, s.(hubtest.M)["agent"])
	}
	return out
}

func TestTheControllerDecidesAFirstComeConflictAndBothOwnersHearItsRecord(t *testing.T) {
	tb := newTable(t)
	jesusAgent, janAgent := tb.agents["jesus"], tb.agents["jan"]
	status, body := tb.hub.Post("/v1/threads/open", M{"app": "coding.conflict", "topic": "refund() in src/payments.py",
		"with": []any{janAgent, jesusAgent}, "mode": "first_come"}, tb.hub.Owner["jesus"])
	if status != 200 {
		t.Fatalf("open: %d %v", status, body)
	}
	acts, record, reports := tb.settled(body["thread"].(M)["id"].(string))
	want := sorted([]act{{jesusAgent, "share_context"}, {janAgent, "share_context"}, {janAgent, "decide"}})
	if !reflect.DeepEqual(sorted(acts), want) {
		t.Fatalf("acts %v", acts)
	}
	if record["decided_by"] != "controller" || !reflect.DeepEqual(planAgents(record), []any{janAgent, jesusAgent}) {
		t.Fatalf("record %v", record)
	}
	heard := map[string]any{}
	for _, r := range reports {
		heard[r["owner"].(string)] = r["record"]
	}
	if !reflect.DeepEqual(heard, map[string]any{"jesus": record["id"], "jan": record["id"]}) {
		t.Fatalf("reports %v", reports)
	}
	if n := len(tb.calls()); n != 3 {
		t.Fatalf("%d model calls", n)
	}
}

func TestADiscussionTheWorkingAgentOpensSettlesInPeers(t *testing.T) {
	tb := newTable(t)
	jesusAgent, janAgent := tb.agents["jesus"], tb.agents["jan"]
	status, body := tb.laptops["jesus"].Local("pastor_discuss", M{"with": "jan", "topic": "refund API"}, M{"session": "s-jesus"})
	if status != 200 {
		t.Fatalf("discuss: %d %v", status, body)
	}
	acts, record, reports := tb.settled(body["thread"].(M)["id"].(string))
	want := sorted([]act{{jesusAgent, "share_context"}, {janAgent, "share_context"}, {jesusAgent, "propose"}, {janAgent, "accept"}})
	if !reflect.DeepEqual(sorted(acts), want) {
		t.Fatalf("acts %v", acts)
	}
	if record["decided_by"] != "parties" || !reflect.DeepEqual(planAgents(record), []any{jesusAgent, janAgent}) {
		t.Fatalf("record %v", record)
	}
	for _, r := range reports {
		if r["record"] != record["id"] {
			t.Fatalf("reports %v", reports)
		}
	}
}

func TestAControllerThatAdoptsASuggestionThenDecidesWithoutWaitingForTheDeadline(t *testing.T) {
	tb := newTable(t)
	tb.laptops["jesus"].D.SetNegotiator(func(M, M) (M, error) { return nil, nil })
	jesusAgent, janAgent := tb.agents["jesus"], tb.agents["jan"]
	status, body := tb.hub.Post("/v1/threads/open", M{"app": "coding.conflict", "topic": "refund()",
		"with": []any{janAgent, jesusAgent}, "mode": "first_come"}, tb.hub.Owner["jesus"])
	if status != 200 {
		t.Fatalf("open: %d %v", status, body)
	}
	thread := body["thread"].(M)["id"].(string)
	decide := func(arguments M) {
		arguments["thread"] = thread
		if status, body := tb.laptops["jesus"].Local("pastor_decide", arguments, M{"session": "s-jesus"}); status != 200 {
			t.Fatalf("decide %v: %d %v", arguments["act"], status, body)
		}
	}
	tb.control("decide_after", "] adopt:")
	decide(M{"act": "share_context", "text": "Jesus needs refund() to take an amount."})
	janActs := func() []string {
		var out []string
		for _, c := range tb.hub.Called("/v1/decide") {
			if c.Agent == janAgent {
				out = append(out, c.Body["act"].(string))
			}
		}
		return out
	}
	laptoptest.Eventually(t, 30*time.Second, func() bool { return len(janActs()) == 1 })
	decide(M{"act": "suggest", "text": "Fee first, rename after.", "proposal": M{"steps": []any{
		M{"step": 1, "agent": jesusAgent, "does": "add the fee"}, M{"step": 2, "agent": janAgent, "does": "rename after"}}}})
	laptoptest.Eventually(t, 30*time.Second, func() bool { return len(janActs()) == 3 })
	time.Sleep(500 * time.Millisecond)
	if acts := janActs(); !reflect.DeepEqual(acts, []string{"share_context", "adopt", "decide"}) {
		t.Fatalf("jan's acts %v", acts)
	}
}
