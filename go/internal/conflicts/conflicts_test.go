package conflicts

import (
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/decisions"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/intents"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

// Ports of test_flow_coordinate and test_flow_ladder.

type M = hubtest.M

const (
	space = "github.com/acme/payments"
	jesus = "jesus/claude"
	jan   = "jan/claude"
	start = 1_800_000_000_000
)

func TestMain(m *testing.M) { hubtest.CoverCharts(m, "coordination") }

type ladderCase struct{ *hubtest.Case }

type held struct{ task, claim string }

func newLadderCase(t *testing.T) *ladderCase {
	c := &ladderCase{hubtest.NewCase(t, start, nil, registry.Register, network.Register, delivery.Register, tasks.Register,
		intents.Register, decisions.Register, Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	return c
}

func (c *ladderCase) claimFor(agent, title string) held {
	c.T.Helper()
	id := c.As(agent).OK("/v1/tasks", M{"text": title})["id"].(string)
	return held{id, c.As(agent).OK("/v1/tasks/"+id+"/claim", M{})["claim"].(string)}
}

func (c *ladderCase) request(agent string, h held, file, region string) M {
	c.T.Helper()
	return c.As(agent).OK("/v1/intents/request", M{"task": h.task, "claim": h.claim, "edits": []M{{"file": file, "regions": []string{region}}}})
}

func (c *ladderCase) overlap(t1, t2 held, file, region string) string {
	c.T.Helper()
	if !c.request(jesus, t1, file, region)["granted"].(bool) {
		c.T.Fatal("the holder was denied")
	}
	began := time.Now()
	denied := c.request(jan, t2, file, region)
	if took := time.Since(began); took > 2*time.Second {
		c.T.Fatalf("the coordination took %v to open", took)
	}
	if denied["granted"].(bool) {
		c.T.Fatal("the overlap was granted")
	}
	return denied["coordination"].(string)
}

func (c *ladderCase) act(id, agent, act, text string) M {
	c.T.Helper()
	return c.As(agent).OK("/v1/coordinations/"+id+"/act", M{"act": act, "text": text})
}

func (c *ladderCase) status(id, agent, act string) int {
	status, _ := c.As(agent).Post("/v1/coordinations/"+id+"/act", M{"act": act, "text": "x"})
	return status
}

func TestIntentDenialOpensACoordinationAndSettlesApartOrSharedShape(t *testing.T) {
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Task A"), c.claimFor(jan, "Task B")
	cid := c.overlap(t1, t2, "src/pay.py", "refund")
	coord := c.As(jesus).OK("/v1/coordinations/"+cid, nil)
	hubtest.Eq(t, []any{coord["phase"], coord["task"], coord["humans_asked"], coord["parties"]}, []any{"plans", t1.task, false, []any{jesus, jan}})
	var told []string
	for _, e := range c.Events("message.sent") {
		if e.Thread == t1.task && strings.HasPrefix(e.Data["text"].(string), "Overlap on src/pay.py#refund") {
			told = append(told, e.Data["text"].(string))
		}
	}
	hubtest.Eq(t, len(told), 1)
	opened := c.Events("intent.denied", "intent.overlap", "coord.opened")
	hubtest.Eq(t, []any{opened[0].Type, opened[1].Type, opened[2].Type, opened[2].Thread}, []any{"intent.denied", "intent.overlap", "coord.opened", t1.task})
	c.act(cid, jesus, "plan", "add fee arg")
	planned := c.act(cid, jan, "plan", "pass fee=0")
	hubtest.Eq(t, planned["plans"], M{jesus: "add fee arg", jan: "pass fee=0"})
	settled := c.act(cid, jesus, "shape", "refund(amount, fee=0)")
	hubtest.Eq(t, []any{settled["phase"], settled["outcome"], settled["humans_asked"], settled["resolutions"]}, []any{"settled", "shared_shape", false, 1.0})
	hubtest.Eq(t, c.status(cid, jan, "clash"), 409)
	c.request(jesus, t1, "src/pay.py", "export")
	cid2 := c.request(jan, t2, "src/pay.py", "export")["coordination"].(string)
	apart := c.act(cid2, jan, "apart", "Jan moves to helper()")
	hubtest.Eq(t, []any{apart["phase"], apart["outcome"], apart["humans_asked"]}, []any{"settled", "apart", false})
	_, listed := c.GetList("/v1/coordinations?repo="+space+"&task="+t1.task, c.Owner["jan"])
	hubtest.Eq(t, len(listed), 2)
	_, mine := c.GetList("/v1/coordinations", c.Tokens[jan])
	hubtest.Eq(t, mine[1]["id"], cid2)
	hubtest.Eq(t, c.status(cid2, jan, "plan"), 409)
}

func TestAThirdAgentJoinsTheOpenCoordinationAndADenialAgainIsTheSame(t *testing.T) {
	c := newLadderCase(t)
	third := "jan/claude-code#2"
	c.Join(third, space, "", true)
	t1, t2, t3 := c.claimFor(jesus, "Task 1"), c.claimFor(jan, "Task 2"), c.claimFor(third, "Task 3")
	c.request(jesus, t1, "src/core.py", "run")
	c1 := c.request(jan, t2, "src/core.py", "run")["coordination"]
	hubtest.Eq(t, c.request(jan, t2, "src/core.py", "run")["coordination"], c1)
	hubtest.Eq(t, c.request(third, t3, "src/core.py", "run.inner")["coordination"], c1)
	coord := c.As(third).OK("/v1/coordinations/"+c1.(string), nil)
	hubtest.Eq(t, coord["parties"], []any{jesus, jan, third})
	hubtest.Eq(t, len(c.Events("coord.joined")), 1)
	hubtest.Eq(t, c.status(c1.(string), "jan/claude-code#2", "apart"), 200)
}

func TestASameTaskClashSkipsTheDebateAndSettlesAsTheOwnersCall(t *testing.T) {
	c := newLadderCase(t)
	t1 := c.claimFor(jesus, "Shared task")
	var id string
	c.Write(func(tx *store.Tx) (err error) {
		id, err = openFromDenial(tx, intents.Denial{Space: space, HolderTask: t1.task, HolderAgent: jesus, RequesterTask: t1.task,
			RequesterAgent: jan, File: "src/core.py", Region: "run", Note: "same task sub-edit"})
		return
	})
	coord := c.As(jesus).OK("/v1/coordinations/"+id, nil)
	hubtest.Eq(t, []any{coord["phase"], coord["outcome"], coord["same_task"], coord["humans_asked"], coord["summary"]},
		[]any{"settled", "owner_call", true, false, "same task sub-edit"})
}

func TestTheOwnersCallIsAcceptedOrContestedAndADebateAgrees(t *testing.T) {
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Owner task"), c.claimFor(jan, "Other task")
	cid := c.overlap(t1, t2, "src/a.py", "fn1")
	hubtest.Eq(t, c.status(cid, jan, "argue"), 409)
	c.act(cid, jesus, "clash", "")
	hubtest.Eq(t, c.status(cid, jan, "owner_call"), 403)
	hubtest.Eq(t, c.status(cid, jesus, "accept"), 403)
	hubtest.Eq(t, c.status(cid, jesus, "contest"), 403)
	c.act(cid, jesus, "owner_call", "keep sync API")
	settled := c.act(cid, jan, "accept", "")
	hubtest.Eq(t, []any{settled["phase"], settled["outcome"], settled["humans_asked"], settled["summary"]}, []any{"settled", "owner_call", false, "keep sync API"})
	cid2 := c.overlap(t1, t2, "src/a.py", "fn2")
	c.act(cid2, jan, "clash", "")
	c.act(cid2, jesus, "owner_call", "v1")
	debate := c.act(cid2, jan, "contest", "breaks callers")
	hubtest.Eq(t, []any{debate["phase"], debate["rounds"], debate["humans_asked"]}, []any{"debate", 0.0, false})
	c.act(cid2, jesus, "argue", "keep v1 with alias")
	hubtest.Eq(t, c.status(cid2, jesus, "argue"), 409)
	agreed := c.act(cid2, jan, "agree", "alias works")
	hubtest.Eq(t, []any{agreed["phase"], agreed["outcome"], agreed["humans_asked"]}, []any{"settled", "debate_agreed", false})
	hubtest.Eq(t, c.status(cid2, "jan/claude", "frobnicate"), 400)
}

func (c *ladderCase) toDebate(cid string) {
	c.act(cid, jesus, "clash", "")
	c.act(cid, jesus, "owner_call", "option A")
	c.act(cid, jan, "contest", "prefer B")
}

func TestDebateExhaustionAsksTheOwnersOnceWhileParetoIsOffAndAnOverrideSettles(t *testing.T) {
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Owner task"), c.claimFor(jan, "Other task")
	cid := c.overlap(t1, t2, "src/b.py", "work")
	c.toDebate(cid)
	var after M
	for r := 0; r < 3; r++ {
		c.act(cid, jesus, "argue", "A")
		after = c.act(cid, jan, "argue", "B")
	}
	hubtest.Eq(t, []any{after["phase"], after["rounds"], after["humans_asked"], after["decider"]}, []any{"owners_asked", 3.0, true, "owners"})
	asked := 0
	for _, e := range c.Events("message.sent") {
		if strings.HasPrefix(e.Data["text"].(string), "Agents could not settle the clash") {
			asked++
			hubtest.Eq(t, e.Data["to"], []any{M{"kind": "owner", "id": "jesus"}, M{"kind": "owner", "id": "jan"}})
		}
	}
	hubtest.Eq(t, asked, 1)
	hubtest.Eq(t, c.status(cid, jesus, "judge_pick"), 409)
	status, _ := c.Post("/v1/decisions/"+cid+"/override", M{"choice": "option A", "by": "jan"}, c.Owner["jesus"])
	hubtest.Eq(t, status, 403)
	decided := c.OK("/v1/decisions/"+cid+"/override", M{"choice": "option A", "reason": "simpler"}, c.Owner["jesus"])
	hubtest.Eq(t, []any{decided["phase"], decided["outcome"], decided["decider"], decided["resolutions"], decided["summary"]},
		[]any{"settled", "owners_decided", "jesus", 1.0, "option A (simpler)"})
	status, _ = c.Post("/v1/decisions/"+cid+"/override", M{"choice": "option B"}, c.Owner["jan"])
	hubtest.Eq(t, status, 409)
	hubtest.Eq(t, c.Events("decision.override")[0].Data["choice"], "option A")
}

func TestADebateDeadlineAndTheOwnersSilentForADayLeaveTheTaskOwnersCallStanding(t *testing.T) {
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Owner task"), c.claimFor(jan, "Other task")
	cid := c.overlap(t1, t2, "src/c.py", "run")
	c.act(cid, jesus, "clash", "")
	c.act(cid, jesus, "owner_call", "keep default")
	c.act(cid, jan, "contest", "no")
	c.Tick(10*60*1000 + 1)
	mid := c.As(jesus).OK("/v1/coordinations/"+cid, nil)
	hubtest.Eq(t, []any{mid["phase"], mid["humans_asked"]}, []any{"owners_asked", true})
	c.Tick(24*60*60*1000 - 1)
	hubtest.Eq(t, c.As(jesus).OK("/v1/coordinations/"+cid, nil)["phase"], "owners_asked")
	c.Tick(1)
	final := c.As(jesus).OK("/v1/coordinations/"+cid, nil)
	hubtest.Eq(t, []any{final["phase"], final["outcome"], final["decider"], final["summary"]}, []any{"settled", "owner_call_silent", jesus, "keep default"})
}

func TestTheParetoFlagRoutesADeadlockToTheJudgeWithoutAskingHumans(t *testing.T) {
	t.Setenv("PASTOR_PARETO_ENABLED", "true")
	t.Setenv("PASTOR_LADDER_ROUNDS", "1")
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Owner task"), c.claimFor(jan, "Other task")
	cid := c.overlap(t1, t2, "src/d.py", "score")
	c.toDebate(cid)
	c.act(cid, jesus, "argue", "A1")
	after := c.act(cid, jan, "argue", "B1")
	hubtest.Eq(t, []any{after["phase"], after["humans_asked"], after["decider"]}, []any{"pareto", false, "judge"})
	picked := c.act(cid, jesus, "judge_pick", "B wins CI")
	hubtest.Eq(t, []any{picked["phase"], picked["outcome"], picked["humans_asked"]}, []any{"settled", "pareto_picked", false})
	other := c.overlap(t1, t2, "src/d.py", "other")
	c.toDebate(other)
	c.Tick(10*60*1000 + 1)
	hubtest.Eq(t, c.As(jan).OK("/v1/coordinations/"+other, nil)["phase"], "pareto")
	hubtest.Eq(t, c.OK("/v1/decisions/"+other+"/override", M{"choice": "A"}, c.Frontend["jan"])["outcome"], "owners_decided")
}

func TestAnOwnerOverridesAtEveryRungBeforeTheOwnersAreAsked(t *testing.T) {
	c := newLadderCase(t)
	c.OK("/v1/network/invite", M{"login": "ana"}, c.Owner["jesus"])
	ana := c.OK("/v1/network/join", M{"login": "ana"}, c.Frontend["jesus"])["token"].(string)
	c.OK("/v1/network/access", M{"login": "ana", "repos": []string{space}}, c.Frontend["jesus"])
	t1, t2 := c.claimFor(jesus, "Owner task"), c.claimFor(jan, "Other task")
	rungs := map[string]func(cid string){
		"plans":         func(string) {},
		"owner_decides": func(cid string) { c.act(cid, jesus, "clash", "") },
		"debate":        c.toDebate,
	}
	for rung, reach := range rungs {
		cid := c.overlap(t1, t2, "src/e.py", "fn_"+strings.ReplaceAll(rung, "_", ""))
		reach(cid)
		hubtest.Eq(t, c.As(jan).OK("/v1/coordinations/"+cid, nil)["phase"], rung)
		status, _ := c.Post("/v1/decisions/"+cid+"/override", M{"choice": "A"}, ana)
		hubtest.Eq(t, status, 403)
		hubtest.Eq(t, c.OK("/v1/decisions/"+cid+"/override", M{"choice": "A"}, c.Owner["jan"])["outcome"], "owners_decided")
	}
	status, out := c.Post("/v1/decisions/c_UNKNOWN/override", M{"choice": "A"}, c.Owner["jan"])
	hubtest.Eq(t, []any{status, out["error"]}, []any{404, "not_found"})
}

func TestAnOverrideOfADecisionIsTheOwnersChoice(t *testing.T) {
	c := newLadderCase(t)
	opened := c.As(jesus).OK("/v1/threads/open", M{"app": "discuss", "topic": "Which queue?", "with": []string{jan}})
	id := opened["decision"].(M)["id"].(string)
	vetoed := c.OK("/v1/decisions/"+id+"/override", M{"choice": "decide"}, c.Owner["jan"])
	hubtest.Eq(t, vetoed["phase"], "agreed")
	status, out := c.Post("/v1/decisions/"+id+"/override", M{"choice": "pick queue B"}, c.Owner["jan"])
	hubtest.Eq(t, []any{status, out["error"]}, []any{400, "invalid_input"})
}

// The reference's ten scripted overlaps: four apart, three on a shared shape, three clashes of which one is
// contested to the end of its debate. Exactly one owner prompt, and every coordination opens within 2 s.
func TestTenScriptedOverlapsSettleWithExactlyOneOwnerPrompt(t *testing.T) {
	c := newLadderCase(t)
	t1, t2 := c.claimFor(jesus, "Main feature"), c.claimFor(jan, "Parallel feature")
	var outcomes []any
	prompted := 0
	settle := func(res M) {
		outcomes = append(outcomes, res["outcome"])
		if res["humans_asked"].(bool) {
			prompted++
		}
	}
	for i := 0; i < 4; i++ {
		settle(c.act(c.overlap(t1, t2, "src/apart_"+string(rune('0'+i))+".py", "fn"), jan, "apart", "separate"))
	}
	for i := 0; i < 3; i++ {
		settle(c.act(c.overlap(t1, t2, "src/shape_"+string(rune('0'+i))+".py", "fn"), jesus, "shape", "compatible"))
	}
	accept := c.overlap(t1, t2, "src/clash_0.py", "fn")
	c.act(accept, jesus, "clash", "")
	c.act(accept, jesus, "owner_call", "mine")
	settle(c.act(accept, jan, "accept", ""))
	agree := c.overlap(t1, t2, "src/clash_1.py", "fn")
	c.act(agree, jesus, "clash", "")
	c.act(agree, jesus, "owner_call", "mine")
	c.act(agree, jan, "contest", "why")
	settle(c.act(agree, jan, "agree", "ok"))
	deadlock := c.overlap(t1, t2, "src/clash_2.py", "fn")
	c.act(deadlock, jesus, "clash", "")
	c.act(deadlock, jesus, "owner_call", "A")
	c.act(deadlock, jan, "contest", "B")
	for r := 0; r < 3; r++ {
		c.act(deadlock, jesus, "argue", "A")
		c.act(deadlock, jan, "argue", "B")
	}
	settle(c.OK("/v1/decisions/"+deadlock+"/override", M{"choice": "A"}, c.Owner["jesus"]))
	hubtest.Eq(t, outcomes, []any{"apart", "apart", "apart", "apart", "shared_shape", "shared_shape", "shared_shape", "owner_call",
		"debate_agreed", "owners_decided"})
	hubtest.Eq(t, prompted, 1)
	asked := 0
	for _, e := range c.Events("message.sent") {
		if strings.HasPrefix(e.Data["text"].(string), "Agents could not settle the clash") {
			asked++
		}
	}
	hubtest.Eq(t, []any{asked, len(c.Events("ladder.owners_asked"))}, []any{1, 1})
}
