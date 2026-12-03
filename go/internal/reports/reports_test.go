package reports_test

import (
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/reports"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// Ports of test_reports and test_flow_report.

type M = hubtest.M

const (
	space    = "github.com/jcllobet/pastor-ai"
	jesus    = "jesus/codex#1"
	jan      = "jan/claude-code#1"
	openedMS = 1_795_238_900_000
)

var (
	steps   = [][2]string{{jesus, "add an optional reason to refund() options"}, {jan, "switch the nine callers to the options"}}
	planted = []string{"SIDE-CONDITION jan also rewrites refunds.tsx", "ASIDE the return type changes too"}
	policy  = map[string]string{"PASTOR_VETO_WINDOW_S": "10", "PASTOR_OWNER_SILENCE_S": "1800", "PASTOR_DECISION_DEADLINE_S": "600",
		"PASTOR_DECISION_QUOTA": "3", "PASTOR_DEBATE_ROUNDS": "2"}
)

func plan(s ...[2]string) M {
	var list []M
	for i, step := range s {
		list = append(list, M{"step": i + 1, "agent": step[0], "does": step[1]})
	}
	return M{"schema": "plan@1", "value": M{"steps": list}}
}

type reportCase struct {
	*hubtest.Case
	ids int
}

func newReportCase(t *testing.T) *reportCase {
	for k, v := range policy {
		t.Setenv(k, v)
	}
	c := &reportCase{Case: hubtest.NewCase(t, openedMS, nil, components.Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	return c
}

func (c *reportCase) open() (string, M) {
	c.T.Helper()
	out := c.As(jesus).OK("/v1/threads/open", M{"app": "discuss", "topic": "How do refund() changes land?", "with": []string{jan}})
	return out["thread"].(M)["id"].(string), out["decision"].(M)
}

func (c *reportCase) envelope(agent, act, thread string, extra M) M {
	c.ids++
	e := M{"id": fmt.Sprintf("01ACT%021d", c.ids), "from": agent, "to": []M{{"kind": "thread", "id": thread}}, "act": act,
		"text": agent + " " + act, "thread": thread}
	for k, v := range extra {
		e[k] = v
	}
	return e
}

func (c *reportCase) act(agent, act, thread string, extra M) M {
	c.T.Helper()
	e := c.envelope(agent, act, thread, extra)
	c.As(agent).OK("/v1/decide", e)
	return e
}

func (c *reportCase) shared(thread string) {
	for _, a := range []string{jesus, jan} {
		c.act(a, "share_context", thread, nil)
	}
}

func (c *reportCase) agreed(thread string) {
	c.shared(thread)
	proposal := c.act(jesus, "propose", thread, M{"data": []M{plan(steps...)}})
	c.act(jan, "accept", thread, M{"in_reply_to": proposal["id"]})
}

func (c *reportCase) recorded(thread string) M {
	c.T.Helper()
	c.Tick(10_000)
	return c.As(jesus).OK("/v1/threads/show", M{"thread": thread})["record"].(M)
}

func (c *reportCase) delivered(thread string) []M {
	var out []M
	for _, e := range c.Events("report.delivered") {
		if e.Thread == thread {
			out = append(out, e.Data)
		}
	}
	return out
}

func (c *reportCase) hubMessages(thread string) []M {
	var out []M
	for _, e := range c.Events("message.sent") {
		if e.Thread == thread && e.Actor == "hub" {
			out = append(out, e.Data)
		}
	}
	return out
}

func contains(t *testing.T, text, want string) {
	t.Helper()
	if !strings.Contains(text, want) {
		t.Fatalf("%q is not in:\n%s", want, text)
	}
}

func TestBothOwnersGetOneReportEachCitingTheRecordTheDecisionWrote(t *testing.T) {
	c := newReportCase(t)
	thread, decision := c.open()
	c.agreed(thread)
	record := c.recorded(thread)
	got := c.delivered(thread)
	var owners []string
	byOwner := map[string]string{}
	for _, r := range got {
		owners = append(owners, r["owner"].(string))
		hubtest.Eq(t, []any{r["record"], r["decision"]}, []any{record["id"], decision["id"]})
		for _, s := range steps {
			contains(t, r["text"].(string), s[1])
		}
		byOwner[r["owner"].(string)] = r["text"].(string)
	}
	sort.Strings(owners)
	hubtest.Eq(t, owners, []string{"jan", "jesus"})
	contains(t, byOwner["jesus"], "1. "+jesus+", your agent: "+steps[0][1])
	contains(t, byOwner["jesus"], "2. "+jan+", jan's agent: "+steps[1][1])
	contains(t, byOwner["jan"], "Your agent does step 2; step 2 starts once step 1 is done.")
	contains(t, byOwner["jesus"], "Your agent does step 1; it goes first.")
}

func TestAReportComesFromTheRecordNeverFromWhatTheAgentsSaid(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.shared(thread)
	c.act(jan, "propose", thread, M{"data": []M{plan([2]string{jan, "keep refund() as is"})}, "text": planted[1]})
	proposal := c.act(jesus, "counter", thread, M{"data": []M{plan(steps...)}, "text": "counter with both steps"})
	c.act(jan, "accept", thread, M{"in_reply_to": proposal["id"], "text": planted[0]})
	c.recorded(thread)
	got := c.delivered(thread)
	hubtest.Eq(t, len(got), 2)
	for _, r := range got {
		for _, p := range append(planted, "keep refund() as is") {
			if strings.Contains(r["text"].(string), p) {
				t.Fatalf("the report repeats %q", p)
			}
		}
	}
}

func TestAReportIsWrittenOncePerRecordAndOwner(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.agreed(thread)
	c.recorded(thread)
	var made reports.Record
	raw, _ := json.Marshal(c.Events("decision.made")[0].Data)
	json.Unmarshal(raw, &made)
	var again map[string]any
	c.Write(func(tx *store.Tx) (err error) { again, err = reports.ReportFor(tx, made, thread, space, "jan"); return })
	var first M
	for _, r := range c.delivered(thread) {
		if r["owner"] == "jan" {
			first = r
		}
	}
	hubtest.Eq(t, again, first)
	hubtest.Eq(t, len(c.delivered(thread)), 2)
	hubtest.Eq(t, c.Scalar(`SELECT count(*) FROM reports`), int64(2))
}

func TestOwnersHearAnEscalationWithANoticeAndNoReport(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.shared(thread)
	c.act(jesus, "escalate", thread, nil)
	notices := c.hubMessages(thread)
	hubtest.Eq(t, len(notices), 1)
	var to []string
	for _, a := range notices[0]["to"].([]any) {
		to = append(to, a.(M)["id"].(string))
	}
	sort.Strings(to)
	hubtest.Eq(t, to, []string{jan, jesus})
	contains(t, notices[0]["text"].(string), "did not settle")
	hubtest.Eq(t, len(c.delivered(thread)), 0)
}

func TestOwnersHearATimeoutWhenAPartyWentOffline(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.Signal(jan, "session_end")
	c.Tick(600_000)
	hubtest.Eq(t, c.As(jesus).OK("/v1/threads/show", M{"thread": thread})["decision"].(M)["phase"], "timed_out")
	notices := c.hubMessages(thread)
	contains(t, notices[len(notices)-1]["text"].(string), "timed out")
	hubtest.Eq(t, len(c.delivered(thread)), 0)
}

func TestComposeNamesEveryStepAndCutsALongReport(t *testing.T) {
	r := reports.Record{ID: "r_1", DecidedBy: "owners", Plan: []reports.Step{{Step: 1, Agent: "jan/a", Does: "x", Refs: []string{"#12"}},
		{Step: 2, Agent: "jesus/a", Does: "y"}, {Step: 3, Agent: "jesus/a", Does: "z"}, {Step: 4, Agent: "ghost/a", Does: "w"}}}
	text := reports.Compose(r, "jesus", "t", map[string]string{"jan/a": "jan", "jesus/a": "jesus"})
	for _, want := range []string{"An owner decided it.", "1. jan/a, jan's agent: x (#12)", "4. ghost/a, no owner: w",
		"Your agent does steps 2 and 3; step 2 starts once step 1 is done."} {
		contains(t, text, want)
	}
	contains(t, reports.Compose(r, "nobody", "t", nil), "None of your agents has a step in this plan.")
	contains(t, reports.Compose(reports.Record{ID: "r_2", DecidedBy: "rule"}, "jan", "t", nil), "The record has no plan steps.")
	long := reports.Compose(reports.Record{ID: "r_3", DecidedBy: "parties", Plan: []reports.Step{{Step: 1, Agent: "a/b", Does: strings.Repeat("é", 5000)}}}, "jan", "t", nil)
	hubtest.Eq(t, []any{len([]rune(long)), strings.HasSuffix(long, "...")}, []any{4000, true})
}

func (c *reportCase) frontendReports(owner string, count int) []M {
	c.T.Helper()
	s := c.Stream(c.Frontend[owner], "", space)
	defer s.Close()
	var got []M
	for len(got) < count {
		e := s.NextEvent(c.T, 5*time.Second)
		if e.Type == "report.delivered" {
			got = append(got, e.Data)
		}
	}
	return got
}

func (c *reportCase) inboxTexts(agent, thread string) []string {
	c.T.Helper()
	var out []string
	for _, m := range c.Inbox(agent, M{"thread": thread}) {
		if m["from"] == "hub" {
			out = append(out, m["framed"].(string))
		}
	}
	return out
}

func TestBothOwnersAgentsAndFrontendsHearTheSameRecord(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.agreed(thread)
	record := c.recorded(thread)
	for _, owner := range []string{"jesus", "jan"} {
		var seen []string
		for _, r := range c.frontendReports(owner, 2) {
			seen = append(seen, r["owner"].(string)+" "+r["record"].(string))
		}
		sort.Strings(seen)
		hubtest.Eq(t, seen, []string{"jan " + record["id"].(string), "jesus " + record["id"].(string)})
	}
	texts := map[string]string{}
	for _, r := range c.delivered(thread) {
		texts[r["owner"].(string)] = r["text"].(string)
	}
	for agent, owner := range map[string]string{jesus: "jesus", jan: "jan"} {
		framed := c.inboxTexts(agent, thread)
		hubtest.Eq(t, len(framed), 1)
		contains(t, framed[0], strings.Split(texts[owner], "\n")[0])
		contains(t, framed[0], "(the Pastor hub, not your owner)")
	}
}

func TestAProvisionalRuleDecisionSaysSoAndHowToReopenIt(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.shared(thread)
	c.act(jan, "propose", thread, M{"data": []M{plan(steps...)}})
	c.act(jesus, "escalate", thread, nil)
	c.Tick(1_800_000)
	record := c.recorded(thread)
	hubtest.Eq(t, []any{record["decided_by"], record["provisional"]}, []any{"rule", true})
	got := c.delivered(thread)
	hubtest.Eq(t, len(got), 2)
	for _, r := range got {
		contains(t, r["text"].(string), "It is provisional")
		contains(t, r["text"].(string), "pastor_discuss")
	}
}

func TestAnOfflineOwnersReportWaitsInDeliveryUntilItsAgentIsBack(t *testing.T) {
	c := newReportCase(t)
	thread, _ := c.open()
	c.agreed(thread)
	c.Signal(jan, "session_end")
	c.recorded(thread)
	var report M
	for _, r := range c.delivered(thread) {
		if r["owner"] == "jan" {
			report = r
		}
	}
	fromHub := map[string]bool{}
	for _, m := range c.hubMessages(thread) {
		fromHub[m["id"].(string)] = true
	}
	var states []any
	for _, e := range c.Events("receipt.updated") {
		if e.Thread == thread && e.Data["recipient"] == jan && fromHub[e.Data["message"].(string)] {
			states = append(states, e.Data["state"])
		}
	}
	hubtest.Eq(t, states, []any{"sent"})
	c.Signal(jan, "session_start")
	contains(t, c.inboxTexts(jan, thread)[0], strings.Split(report["text"].(string), "\n")[0])
}
