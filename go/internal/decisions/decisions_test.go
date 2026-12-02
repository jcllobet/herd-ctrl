package decisions

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// Ports of test_decisions, test_integration_decisions, test_flow_negotiate and test_flow_discuss.

type M = hubtest.M

const (
	space    = "github.com/jcllobet/pastor-ai"
	jesus    = "jesus/codex#1"
	jan      = "jan/claude-code#1"
	grok     = "jesus/grok"
	openedMS = 1_795_238_900_000
)

func TestMain(m *testing.M) { hubtest.CoverCharts(m, "decision") }

var policyEnv = map[string]string{"PASTOR_VETO_WINDOW_S": "10", "PASTOR_OWNER_SILENCE_S": "1800",
	"PASTOR_DECISION_DEADLINE_S": "600", "PASTOR_DECISION_QUOTA": "3", "PASTOR_DEBATE_ROUNDS": "2"}

type table struct {
	*hubtest.Case
	ids int
}

func newTable(t *testing.T, owners ...string) *table {
	for k, v := range policyEnv {
		t.Setenv(k, v)
	}
	c := &table{Case: hubtest.NewCase(t, openedMS, owners, registry.Register, network.Register, delivery.Register, Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	return c
}

func (c *table) open(names []string, by, app string, extra M) (string, M) {
	c.T.Helper()
	if names == nil {
		names = []string{jan}
	}
	if by == "" {
		by = jesus
	}
	if app == "" {
		app = "discuss"
	}
	token := c.Owner[by]
	if strings.Contains(by, "/") {
		token = c.Tokens[by]
	}
	body := M{"app": app, "topic": "How do refund() changes land?", "with": names}
	for k, v := range extra {
		body[k] = v
	}
	out := c.OK("/v1/threads/open", body, token)
	return out["thread"].(M)["id"].(string), out["decision"].(M)
}

func (c *table) envelope(agent, act, thread string, extra M) M {
	c.ids++
	e := M{"id": fmt.Sprintf("01ACT%021d", c.ids), "from": agent, "to": []M{{"kind": "thread", "id": thread}}, "act": act,
		"text": agent + " " + act, "thread": thread}
	for k, v := range extra {
		e[k] = v
	}
	return e
}

func (c *table) act(agent, act, thread string, extra M) (int, M) {
	return c.As(agent).Post("/v1/decide", c.envelope(agent, act, thread, extra))
}

func (c *table) ok(agent, act, thread string, extra M) M {
	c.T.Helper()
	status, out := c.act(agent, act, thread, extra)
	if status != 200 {
		c.T.Fatalf("%s %s: %d %v", agent, act, status, out)
	}
	return out
}

func (c *table) owner(owner, decision, choice string, value any) (int, M) {
	body := M{"decision": decision, "choice": choice}
	if value != nil {
		body["value"] = value
	}
	return c.Post("/v1/owner", body, c.Owner[owner])
}

func (c *table) shared(thread string, agents ...string) {
	if len(agents) == 0 {
		agents = []string{jesus, jan}
	}
	for _, a := range agents {
		c.ok(a, "share_context", thread, nil)
	}
}

func (c *table) events(kind, thread string) []hubtest.Logged {
	var out []hubtest.Logged
	for _, e := range c.Events() {
		if (strings.HasPrefix(e.Type, "decision.") || e.Type == "owner.decision") && (kind == "" || e.Type == kind) &&
			(thread == "" || e.Thread == thread) {
			out = append(out, e)
		}
	}
	return out
}

func (c *table) show(thread string) M {
	c.T.Helper()
	return c.As(jesus).OK("/v1/threads/show", M{"thread": thread})
}

type expect struct {
	t      *testing.T
	status int
	code   string
}

func (c *table) refuses(status int, code string) expect { return expect{c.T, status, code} }

func (e expect) of(got int, out M) M {
	e.t.Helper()
	if got != e.status || out["error"] != e.code {
		e.t.Fatalf("want %d %s, got %d %v", e.status, e.code, got, out)
	}
	return out
}

type step struct{ agent, does string }

func plan(steps ...step) M {
	var list []M
	for i, s := range steps {
		list = append(list, M{"step": i + 1, "agent": s.agent, "does": s.does})
	}
	return M{"schema": "plan@1", "value": M{"steps": list}}
}

func planned(steps ...step) M { return M{"data": []M{plan(steps...)}} }

func (c *table) agreed(thread, proposer, accepter string, steps ...step) M {
	c.T.Helper()
	if len(steps) == 0 {
		steps = []step{{jesus, "add reason to refund options"}}
	}
	c.shared(thread)
	proposal := c.envelope(proposer, "propose", thread, planned(steps...))
	c.As(proposer).OK("/v1/decide", proposal)
	return c.ok(accepter, "accept", thread, M{"in_reply_to": proposal["id"]})
}

func (c *table) recorded(thread string) M {
	c.Tick(10_000)
	return c.show(thread)
}

func asJSON(v any) any {
	raw, _ := json.Marshal(v)
	var out any
	json.Unmarshal(raw, &out)
	return out
}

func TestEveryActOutsideItsModesListIs409ActNotAllowedAndChangesNothing(t *testing.T) {
	c := newTable(t)
	acts := contract.Schemas()["envelope@1"]["properties"].(map[string]any)["act"].(map[string]any)["enum"].([]any)
	for _, mode := range modes {
		thread, _ := c.open(nil, "", "", M{"mode": mode})
		c.shared(thread)
		before := c.show(thread)["decision"]
		for _, a := range acts {
			name := a.(string)
			if name == "step_done" || slices.Contains(contract.ActsByMode[mode], name) {
				continue
			}
			body := c.refuses(409, "act_not_allowed").of(c.act(jesus, name, thread, planned(step{jesus, "x"})))
			if !strings.Contains(body["message"].(string), name) {
				t.Fatal(body)
			}
		}
		hubtest.Eq(t, c.show(thread)["decision"], before)
	}
}

func TestOnlyTheControllerDecidesAdoptsOrRejectsInFirstComeAndItNeverSuggests(t *testing.T) {
	c := newTable(t)
	thread, d := c.open(nil, "", "", M{"mode": "first_come"})
	hubtest.Eq(t, d["controller"], jesus)
	c.shared(thread)
	for _, a := range []string{"decide", "adopt", "reject"} {
		c.refuses(409, "act_not_allowed").of(c.act(jan, a, thread, nil))
	}
	c.refuses(409, "act_not_allowed").of(c.act(jesus, "suggest", thread, planned(step{jesus, "x"})))
}

func (c *table) recordedOnce(thread, decision string) hubtest.Logged {
	c.T.Helper()
	c.agreed(thread, jesus, jan)
	hubtest.Eq(c.T, c.show(thread)["record"], nil)
	for i := 0; i < 3; i++ {
		c.recorded(thread)
	}
	made := c.events("decision.made", thread)
	hubtest.Eq(c.T, []any{len(made), c.Scalar(`SELECT count(*) FROM decision_records WHERE decision = ?`, decision)}, []any{1, int64(1)})
	hubtest.Eq(c.T, c.show(thread)["decision"].(M)["phase"], "closed")
	return made[0]
}

func TestAnAgreementIsRecordedOnceWhenItsVetoWindowCloses(t *testing.T) {
	c := newTable(t)
	thread, d := c.open(nil, "", "", nil)
	record := c.recordedOnce(thread, d["id"].(string)).Data
	raw, _ := json.Marshal(record)
	if err := contract.Parse("decision_record@1", raw, nil); err != nil {
		t.Fatal(err)
	}
	hubtest.Eq(t, []any{record["decided_by"], record["provisional"], record["steps_done"]}, []any{"parties", false, []any{}})
	hubtest.Eq(t, record["plan"], []any{M{"step": 1.0, "agent": jesus, "does": "add reason to refund options"}})
	hubtest.Eq(t, c.show(thread)["record"], record)
	err := c.DB.Write(func(tx *store.Tx) error {
		d, err := get(tx, d["id"].(string), space)
		if err != nil {
			return err
		}
		return writeRecord(tx, d, openedMS, access.Hub)
	})
	hubtest.Eq(t, err.(*platform.Error).Code, "invalid_state")
}

func TestSendingOneActTwiceAppliesItOnce(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	e := c.envelope(jesus, "share_context", thread, nil)
	first := c.As(jesus).OK("/v1/decide", e)
	hubtest.Eq(t, c.As(jesus).OK("/v1/decide", e), first)
	hubtest.Eq(t, len(c.events("decision.act", thread)), 1)
}

func TestOnlyTheThreadsOwnPartiesActAsThemselves(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.Join("jan/codex#2", space, "", true)
	c.Join(grok, space, "hosted_agent", true)
	c.Write(func(tx *store.Tx) error { _, err := join(tx, thread, space, grok, "observer", nil); return err })
	c.refuses(403, "forbidden").of(c.act(grok, "share_context", thread, nil))
	c.refuses(403, "forbidden").of(c.act("jan/codex#2", "share_context", thread, nil))
	c.refuses(403, "forbidden").of(c.As(jesus).Post("/v1/decide", c.envelope(jan, "share_context", thread, nil)))
	c.refuses(404, "not_found").of(c.act(jesus, "share_context", "t_unknown", nil))
	threadless := c.envelope(jesus, "share_context", thread, nil)
	threadless["thread"] = nil
	c.refuses(400, "invalid_input").of(c.As(jesus).Post("/v1/decide", threadless))
}

func TestADecisionInAnotherSpaceDoesNotExistForTheCaller(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	card := M{"agent": "jan/codex#9", "owner": "jan", "space": "github.com/jan/other", "kind": "local_harness"}
	c.Tokens["jan/codex#9"] = c.OK("/v1/agents/register", card, c.Owner["jan"])["token"].(string)
	c.refuses(404, "not_found").of(c.act("jan/codex#9", "share_context", thread, nil))
}

func TestEachPartyHasItsOwnQuotaOfCountedMessages(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	for i, a := range []string{jesus, jan, jesus, jan, jesus, jan} {
		c.ok(a, "counter", thread, planned(step{a, fmt.Sprintf("plan %d", i)}))
	}
	body := c.refuses(409, "invalid_state").of(c.act(jesus, "propose", thread, planned(step{jesus, "one more"})))
	if !strings.Contains(body["message"].(string), "3 counted messages") {
		t.Fatal(body)
	}
	hubtest.Eq(t, c.show(thread)["decision"].(M)["quota_used"], M{jesus: 3.0, jan: 3.0})
}

func TestAProposalCarriesAPlanAndAnAcceptCarriesNoConditions(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	c.refuses(400, "invalid_input").of(c.act(jesus, "propose", thread, nil))
	empty := M{"data": []M{{"schema": "plan@1", "value": M{"steps": []any{}}}}}
	body := c.refuses(400, "invalid_input").of(c.act(jesus, "propose", thread, empty))
	if !strings.Contains(body["message"].(string), "$.data[0].value.steps") {
		t.Fatal(body)
	}
	c.ok(jesus, "propose", thread, planned(step{jesus, "first"}))
	body = c.refuses(400, "invalid_input").of(c.act(jan, "accept", thread, planned(step{jan, "only if"})))
	if !strings.Contains(body["message"].(string), "no conditions") {
		t.Fatal(body)
	}
}

func TestAnAcceptForAProposalNoLongerOnTheTableIsRefused(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	first := c.envelope(jesus, "propose", thread, planned(step{jesus, "first"}))
	c.As(jesus).OK("/v1/decide", first)
	c.ok(jan, "counter", thread, planned(step{jan, "second"}))
	c.refuses(409, "invalid_state").of(c.act(jesus, "accept", thread, M{"in_reply_to": first["id"]}))
	hubtest.Eq(t, c.ok(jesus, "accept", thread, nil)["phase"], "agreed")
}

func TestADebatePartyConcedesOnlyAfterHearingEveryStandingPosition(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", M{"mode": "debate"})
	c.shared(thread)
	body := c.refuses(409, "invalid_state").of(c.act(jesus, "concede", thread, nil))
	if !strings.Contains(body["message"].(string), jan) {
		t.Fatal(body)
	}
	c.ok(jan, "argue", thread, planned(step{jan, "keep the positional argument"}))
	hubtest.Eq(t, c.ok(jesus, "concede", thread, nil)["phase"], "agreed")
}

func TestTheModeChangesOnceWhenEveryPartyAsksForTheSameOne(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.shared(thread)
	c.ok(jesus, "propose", thread, planned(step{jesus, "first"}))
	debate := M{"data": []M{{"schema": "mode@1", "value": M{"mode": "debate"}}}}
	hubtest.Eq(t, c.ok(jesus, "change_mode", thread, debate)["mode"], "peers")
	switched := c.ok(jan, "change_mode", thread, debate)
	hubtest.Eq(t, []any{switched["mode"], switched["mode_set_by"], switched["mode_changes"], switched["quota_used"]},
		[]any{"debate", "parties", 1.0, M{}})
	hubtest.Eq(t, len(c.events("decision.mode_changed", thread)), 1)
	peers := M{"data": []M{{"schema": "mode@1", "value": M{"mode": "peers"}}}}
	c.refuses(409, "invalid_state").of(c.act(jesus, "change_mode", thread, peers))
	c.refuses(409, "invalid_state").of(c.owner("jesus", switched["id"].(string), "mode", "first_come"))
}

func TestPartyLimitsPerMode(t *testing.T) {
	c := newTable(t)
	for _, a := range []string{"jan/codex#2", "jan/codex#3", "jesus/claude-code#4"} {
		c.Join(a, space, "", true)
	}
	c.refuses(400, "invalid_input").of(c.As(jesus).Post("/v1/threads/open", M{"app": "discuss", "topic": "five positions", "mode": "debate",
		"with": []string{jan, "jan/codex#2", "jan/codex#3", "jesus/claude-code#4"}}))
	hubtest.Eq(t, c.Scalar(`SELECT count(*) FROM threads`), int64(0))
	thread, _ := c.open([]string{jan, "jan/codex#2", "jan/codex#3"}, "", "", M{"mode": "debate"})
	err := c.DB.Write(func(tx *store.Tx) error {
		_, err := join(tx, thread, space, "jesus/claude-code#4", "party", nil)
		return err
	})
	hubtest.Eq(t, err.(*platform.Error).Code, "invalid_input")
}

func TestTheDeadlineGrowsWithASlowHostedParty(t *testing.T) {
	c := newTable(t)
	c.JoinCard(M{"agent": grok, "space": space, "kind": "hosted_agent",
		"reach": M{"inbound": []string{"webhook"}, "typical_reply_s": 120}}, true)
	_, fast := c.open(nil, "", "", nil)
	_, slow := c.open([]string{jan, grok}, "", "", nil)
	hubtest.Eq(t, fast["budget"].(M)["deadline_ms"], float64(openedMS+600_000))
	hubtest.Eq(t, slow["budget"].(M)["deadline_ms"], float64(openedMS+1_200_000))
}

func TestAThreadHasOneDecisionAtATime(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	err := c.DB.Write(func(tx *store.Tx) error {
		_, err := openDecision(tx, thread, space, "again", "peers", "default")
		return err
	})
	hubtest.Eq(t, err.(*platform.Error).Code, "invalid_state")
}

func TestBudgetsComeFromTheEnvironmentAndNonsenseKeepsTheDefault(t *testing.T) {
	for _, k := range []string{"PASTOR_DECISION_QUOTA", "PASTOR_DEBATE_ROUNDS", "PASTOR_DECISION_DEADLINE_S", "PASTOR_VETO_WINDOW_S", "PASTOR_OWNER_SILENCE_S"} {
		t.Setenv(k, "")
	}
	defaults := policy{3, 2, 600_000, 10_000, 1_800_000}
	hubtest.Eq(t, readPolicy(), defaults)
	t.Setenv("PASTOR_DECISION_DEADLINE_S", "1.5")
	hubtest.Eq(t, readPolicy().deadlineMS, int64(1500))
	t.Setenv("PASTOR_DECISION_DEADLINE_S", "")
	for name, value := range map[string]string{"PASTOR_DECISION_QUOTA": "0", "PASTOR_DEBATE_ROUNDS": "1.5",
		"PASTOR_VETO_WINDOW_S": "-1", "PASTOR_OWNER_SILENCE_S": "soon"} {
		t.Setenv(name, value)
		if p := readPolicy(); p != defaults {
			t.Errorf("%s=%s gave %v", name, value, p)
		}
		t.Setenv(name, "")
	}
}

func TestOwnersChooseOnlyForDecisionsTheirAgentsArePartiesTo(t *testing.T) {
	c := newTable(t, "jesus", "jan", "ana")
	_, d := c.open(nil, "", "", nil)
	id := d["id"].(string)
	c.refuses(403, "forbidden").of(c.owner("ana", id, "decide", nil))
	c.refuses(404, "not_found").of(c.owner("jesus", "d_unknown", "decide", nil))
	c.refuses(403, "forbidden").of(c.As(jesus).Post("/v1/owner", M{"decision": id, "choice": "veto"}))
}

func TestABodyNamesADecisionAndAChoiceThatFitsIt(t *testing.T) {
	c := newTable(t)
	_, d := c.open(nil, "", "", nil)
	id := d["id"].(string)
	for _, body := range []M{{"choice": "veto"}, {"decision": id, "part": "p_1", "choice": "veto"}, {"decision": id, "choice": "drop"},
		{"part": "p_1", "choice": "veto"}, {"decision": id, "choice": "mode", "value": 3},
		{"decision": id, "choice": "decide", "value": M{"steps": "all"}}} {
		c.refuses(400, "invalid_input").of(c.Post("/v1/owner", body, c.Owner["jesus"]))
	}
}

func TestOwnersSetTheModeBeforeResolvingAndTheStricterWins(t *testing.T) {
	c := newTable(t)
	_, d := c.open(nil, "", "", nil)
	id := d["id"].(string)
	status, body := c.owner("jan", id, "mode", "first_come")
	hubtest.Eq(t, []any{status, body["mode"], body["mode_set_by"], body["controller"]}, []any{200, "first_come", "owners", jesus})
	_, body = c.owner("jesus", id, "mode", "debate")
	hubtest.Eq(t, body["mode"], "debate")
	_, kept := c.owner("jan", id, "mode", "peers")
	hubtest.Eq(t, []any{kept["mode"], kept["mode_changes"]}, []any{"debate", 0.0})
}

func TestASubscriberThatFailsRollsBackTheChangeItReactsTo(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	wired := OnEvent
	t.Cleanup(func() { OnEvent = wired })
	OnEvent = append(slices.Clip(wired), func(tx *store.Tx, e events.Event) error {
		return platform.Errorf("invalid_state", "fix it", "the reaction failed")
	})
	c.refuses(409, "invalid_state").of(c.act(jesus, "share_context", thread, nil))
	OnEvent = wired
	hubtest.Eq(t, c.show(thread)["decision"].(M)["phase"], "open")
	hubtest.Eq(t, len(c.events("decision.act", thread)), 0)
}

func TestStepsAreDoneInPlanOrderByTheirOwnAgent(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	c.refuses(404, "not_found").of(c.act(jesus, "step_done", thread, nil))
	c.agreed(thread, jesus, jan, step{jesus, "add reason to refund options"}, step{jan, "switch callers to options"})
	c.refuses(404, "not_found").of(c.act(jesus, "step_done", thread, nil))
	c.recorded(thread)
	c.refuses(409, "invalid_state").of(c.act(jan, "step_done", thread, nil))
	c.refuses(403, "forbidden").of(c.act(jan, "step_done", thread, M{"data": []M{{"schema": "step@1", "value": M{"step": 1}}}}))
	c.refuses(400, "invalid_input").of(c.act(jan, "step_done", thread, M{"data": []M{{"schema": "step@1", "value": M{"step": 9}}}}))
	c.refuses(400, "invalid_input").of(c.act(jan, "step_done", thread, M{"data": []M{{"schema": "step@1", "value": M{"step": 0}}}}))
	c.ok(jesus, "step_done", thread, nil)
	c.ok(jan, "step_done", thread, nil)
	var done [][]any
	for _, e := range c.events("decision.step_done", thread) {
		done = append(done, []any{e.Actor, e.Data["steps_done"]})
	}
	hubtest.Eq(t, done, [][]any{{jesus, []any{1.0}}, {jan, []any{1.0, 2.0}}})
	hubtest.Eq(t, c.show(thread)["record"].(M)["steps_done"], []any{1.0, 2.0})
	c.refuses(409, "invalid_state").of(c.act(jan, "step_done", thread, nil))
}

// test_integration_decisions: decision acts are messages of the thread.
func TestEachActIsStoredOnceShownInTheThreadAndHandedToTheOtherParty(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	steps := plan(step{jesus, "add reason to refund()"}, step{jan, "switch export to the new refund()"})
	var acts []M
	for _, a := range []struct {
		agent, act, text string
		data             bool
	}{{jesus, "share_context", "Jesus needs a reason on every refund.", false}, {jan, "share_context", "Jan's export reads refund() positionally.", false},
		{jesus, "propose", "Add reason last, with a default.", true}, {jan, "accept", "Agreed.", false}} {
		e := c.envelope(a.agent, a.act, thread, M{"text": a.text})
		if a.data {
			e["data"] = []M{steps}
		}
		d := c.As(a.agent).OK("/v1/decide", e)
		acts = append(acts, e)
		if a.act == "accept" {
			hubtest.Eq(t, d["phase"], "agreed")
		}
	}
	shown := c.OK("/v1/threads/show", M{"thread": thread}, c.Owner["jan"])["messages"].([]any)
	var got, want [][]any
	for _, m := range shown {
		got = append(got, []any{m.(M)["id"], m.(M)["act"], m.(M)["from"]})
	}
	for _, e := range acts {
		want = append(want, []any{e["id"], e["act"], e["from"]})
	}
	hubtest.Eq(t, got, want)
	inbox := map[string]map[string]M{}
	for _, a := range []string{jesus, jan} {
		inbox[a] = map[string]M{}
		for _, m := range c.Inbox(a, nil) {
			inbox[a][m["id"].(string)] = m
		}
	}
	for _, e := range acts {
		other := jan
		if e["from"] == jan {
			other = jesus
		}
		framed := inbox[other][e["id"].(string)]["framed"].(string)
		if !strings.Contains(framed, fmt.Sprintf("act %s:\n<<<PASTOR_DATA\n%s\nPASTOR_DATA>>>", e["act"], e["text"])) {
			t.Fatal(framed)
		}
	}
	hubtest.Eq(t, inbox[jan][acts[2]["id"].(string)]["data"], asJSON([]M{steps}))
}

func TestSendingOneActTwiceMakesOneMessageAndOneAct(t *testing.T) {
	c := newTable(t)
	thread, _ := c.open(nil, "", "", nil)
	e := c.envelope(jesus, "share_context", thread, M{"id": platform.NewID("")})
	c.As(jesus).OK("/v1/decide", e)
	c.As(jesus).OK("/v1/decide", e)
	var sent, acted []any
	for _, m := range c.Events("message.sent") {
		sent = append(sent, m.Data["id"])
	}
	for _, a := range c.Events("decision.act") {
		acted = append(acted, a.Data["message"])
	}
	hubtest.Eq(t, []any{sent, acted}, []any{[]any{e["id"]}, []any{e["id"]}})
}

// Owners switch the mode of a decision being resolved once, to any other mode the parties could pick.
func TestOwnersSwitchAResolvingDecisionToEveryOtherMode(t *testing.T) {
	c := newTable(t)
	for _, from := range switchable {
		for _, to := range switchable {
			if from == to {
				continue
			}
			thread, d := c.open(nil, "", "", M{"mode": from})
			c.shared(thread)
			_, switched := c.owner("jan", d["id"].(string), "mode", to)
			hubtest.Eq(t, []any{switched["mode"], switched["phase"], switched["mode_set_by"], switched["mode_changes"]},
				[]any{to, "resolving", "owners", 1.0})
			c.refuses(409, "invalid_state").of(c.owner("jesus", d["id"].(string), "mode", from))
		}
	}
	thread, d := c.open(nil, "", "", M{"mode": "pareto"})
	c.shared(thread)
	c.refuses(409, "invalid_state").of(c.owner("jan", d["id"].(string), "mode", "debate"))
	c.Tick(0)
	hubtest.Eq(t, c.show(thread)["decision"].(M)["mode"], "peers")
}
