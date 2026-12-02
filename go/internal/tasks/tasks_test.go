package tasks

import (
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
)

// Ports of test_flow_task_claim, test_flow_pause and test_flow_resume (the hub's side), and the task parts of
// test_follower that are not about Board.

type M = hubtest.M

const (
	space  = "github.com/acme/payments"
	ledger = "github.com/acme/ledger"
	jesus  = "jesus/claude"
	jan    = "jan/claude"
	start  = 1_800_000_000_000
	minute = 60_000
)

// The watcher's tests take the moves of an offered task, which only the watcher makes.
func TestMain(m *testing.M) {
	hubtest.CoverCharts(m, "task", "suggestion", "-task:offered", "-task:paused:OFFER")
}

type taskCase struct{ *hubtest.Case }

func newTaskCase(t *testing.T) *taskCase {
	c := &taskCase{hubtest.NewCase(t, start, nil, registry.Register, network.Register, delivery.Register, Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	return c
}

type holding struct{ task, claim string }

func (c *taskCase) newTask(agent, text string) M {
	c.T.Helper()
	return c.As(agent).OK("/v1/tasks", M{"text": text})
}

func (c *taskCase) claimed(agent string) holding {
	c.T.Helper()
	id := c.newTask(agent, "Add the refunds CSV export")["id"].(string)
	got := c.As(agent).OK("/v1/tasks/"+id+"/claim", M{})
	return holding{id, got["claim"].(string)}
}

func (c *taskCase) record(h holding, seq int, agent, kind string, extra M) M {
	return M{"claim": h.claim, "record": hubtest.Record(h.task, space, seq, agent, kind, extra)}
}

func (c *taskCase) refused(status int, code string, path string, body any, token string) M {
	c.T.Helper()
	var got int
	var out M
	if body == nil {
		got, out = c.Get(path, token)
	} else {
		got, out = c.Post(path, body, token)
	}
	if got != status || out["error"] != code {
		c.T.Fatalf("%s: want %d %s, got %d %v", path, status, code, got, out)
	}
	return out
}

func (c *taskCase) task(id string) M {
	c.T.Helper()
	return c.OK("/v1/tasks/"+id, nil, c.Owner["jesus"])
}

func (c *taskCase) records(id string) []any {
	c.T.Helper()
	return c.OK("/v1/tasks/"+id+"/records", nil, c.Owner["jesus"])["records"].([]any)
}

// heard lists the framed messages an agent (or a person's token) got that hold needle.
func (c *taskCase) heard(token, needle string) []string {
	c.T.Helper()
	var out []string
	for _, m := range c.OK("/v1/inbox", M{"after_seq": 0}, token)["messages"].([]any) {
		if framed := m.(M)["framed"].(string); strings.Contains(framed, needle) {
			out = append(out, framed)
		}
	}
	return out
}

func TestANewTaskIsReadyInItsRepositoryAndOfferedToTheOtherReaders(t *testing.T) {
	c := newTaskCase(t)
	task := c.newTask(jesus, "Add the refunds CSV export\n\nInclude refunds of every currency.")
	hubtest.Eq(t, []any{task["state"], task["space"], task["title"], task["text"]},
		[]any{"ready", space, "Add the refunds CSV export", "Add the refunds CSV export\n\nInclude refunds of every currency."})
	shown := c.As(jan).OK("/v1/threads/show", M{"thread": task["id"]})["thread"].(M)
	hubtest.Eq(t, shown["app"], "task")
	hubtest.Eq(t, len(c.heard(c.Tokens[jan], "Task "+task["id"].(string)+" is ready")), 1)
	hubtest.Eq(t, len(c.heard(c.Tokens[jesus], "is ready")), 0)
	again := c.As(jesus).OK("/v1/tasks", M{"text": "retried", "id": "c1"})
	hubtest.Eq(t, c.As(jesus).OK("/v1/tasks", M{"text": "retried", "id": "c1"})["id"], again["id"])
	ready := c.Events("task.ready")
	hubtest.Eq(t, len(ready), 2)
	c.refused(400, "invalid_input", "/v1/tasks", M{"text": "no repository"}, c.Owner["jesus"])
	owned := c.OK("/v1/tasks", M{"text": "an owner's task", "space": "git@github.com:Acme/Payments.git"}, c.Owner["jesus"])
	hubtest.Eq(t, owned["space"], space)
}

func TestOneAgentClaimsAndBecomesTheController(t *testing.T) {
	c := newTaskCase(t)
	task := c.newTask(jesus, "Add the refunds CSV export")["id"].(string)
	got := c.As(jesus).OK("/v1/tasks/"+task+"/claim", M{})
	hubtest.Eq(t, []any{got["task"].(M)["state"], got["task"].(M)["controller"], got["epoch"]}, []any{"working", jesus, 1.0})
	body := c.refused(409, "task_claimed", "/v1/tasks/"+task+"/claim", M{}, c.Tokens[jan])
	hubtest.Eq(t, body["message"], "task "+task+" is working, held by "+jesus)
	parties := c.As(jan).OK("/v1/threads/show", M{"thread": task})["thread"].(M)["participants"]
	hubtest.Eq(t, parties, []any{M{"agent": jesus, "role": "party"}})
}

func TestAStaleClaimCannotWriteToACompletedTask(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "completed", nil))
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/renew", M{"claim": h.claim}, c.Tokens[jesus])
}

func TestOnlyTheControllerWritesEvenWithTheClaimToken(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/renew", M{"claim": h.claim}, c.Tokens[jan])
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/snapshot", M{"claim": "tc_forged"}, c.Tokens[jesus])
}

func TestAPausedAndResumedTaskRefusesTheOldClaim(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	resets := int64(start + 3_600_000)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "paused", M{"resets_at_ms": resets}))
	task := c.task(h.task)
	hubtest.Eq(t, []any{task["state"], task["paused"].(M)["reason"], task["paused"].(M)["resets_at_ms"]}, []any{"paused", "usage_limit", float64(resets)})
	c.refused(409, "invalid_state", "/v1/tasks/"+h.task+"/resume", M{}, c.Tokens[jan])
	resumed := c.As(jesus).OK("/v1/tasks/"+h.task+"/resume", M{})
	hubtest.Eq(t, resumed["task"].(M)["state"], "working")
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/renew", M{"claim": h.claim}, c.Tokens[jesus])
	c.As(jesus).OK("/v1/tasks/"+h.task+"/renew", M{"claim": resumed["claim"]})
}

// A person's own next session continues their paused work: any agent of that owner, registered in the
// repository, on a harness whose hooks ask Pastor before every edit.
func TestAnotherSessionOfThePausersOwnerResumesTheTask(t *testing.T) {
	c := newTaskCase(t)
	const next, hookless, elsewhere = "jesus/codex#s2", "jesus/plain", "jesus/codex#s3"
	c.JoinCard(M{"agent": next, "space": space, "kind": "local_harness", "harness": "codex"}, true)
	c.Join(hookless, space, "", true)
	c.JoinCard(M{"agent": elsewhere, "space": ledger, "kind": "local_harness", "harness": "codex"}, true)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "paused", nil))
	c.refused(409, "invalid_state", "/v1/tasks/"+h.task+"/resume", M{}, c.Tokens[jan])
	c.refused(403, "forbidden", "/v1/tasks/"+h.task+"/resume", M{}, c.Tokens[hookless])
	c.refused(404, "not_found", "/v1/tasks/"+h.task+"/resume", M{}, c.Tokens[elsewhere])
	resumed := c.As(next).OK("/v1/tasks/"+h.task+"/resume", M{})
	hubtest.Eq(t, []any{resumed["task"].(M)["state"], resumed["task"].(M)["controller"]}, []any{"working", next})
	c.As(next).OK("/v1/tasks/"+h.task+"/renew", M{"claim": resumed["claim"]})
}

func TestEachWayAHeldTaskStopsPausesItWithItsReasonAndKeepsTheReset(t *testing.T) {
	c := newTaskCase(t)
	far := int64(start + 9*24*3_600_000)
	near := int64(start + 3_600_000)
	for _, row := range []struct {
		reason string
		resets any
		kept   any
	}{
		{"usage_limit", near, float64(near)}, {"usage_limit", far, nil}, {"rate_limit", nil, nil}, {"session_closed", nil, nil},
		{"stopped", nil, nil}, {"stalled", nil, nil}, {"usage_low", near, float64(near)},
	} {
		h := c.claimed(jesus)
		c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "paused", M{"reason": row.reason, "resets_at_ms": row.resets}))
		paused := c.task(h.task)["paused"].(M)
		hubtest.Eq(t, []any{paused["reason"], paused["resets_at_ms"], paused["by"]}, []any{row.reason, row.kept, jesus})
		last := c.records(h.task)[0].(M)
		hubtest.Eq(t, []any{last["kind"], last["reason"]}, []any{"paused", row.reason})
	}
}

func TestALapsedLeasePausesTheTaskWithARecordInsteadOfMakingItReady(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/snapshot", M{"claim": h.claim, "snapshot": M{"ref": "refs/pastor/work/" + h.task,
		"commit": strings.Repeat("4b7d2a91", 5), "taken_at_ms": start}})
	c.Tick(10 * minute)
	task := c.task(h.task)
	hubtest.Eq(t, []any{task["state"], task["paused"].(M)["by"], task["paused"].(M)["reason"]}, []any{"paused", jesus, "lease_lapsed"})
	recs := c.records(h.task)
	hubtest.Eq(t, len(recs), 1)
	r := recs[0].(M)
	hubtest.Eq(t, []any{r["kind"], r["reason"], r["agent"], r["snapshot"].(M)["commit"]}, []any{"paused", "lease_lapsed", "hub", strings.Repeat("4b7d2a91", 5)})
	if !strings.Contains(r["note"].(string), "The newest snapshot is 4b7d2a914b7d on refs/pastor/work/") {
		t.Fatal(r["note"])
	}
	c.refused(409, "invalid_state", "/v1/tasks/"+h.task+"/claim", M{}, c.Tokens[jan])
}

func TestAUsedUpSliceWaitsForACheckIn(t *testing.T) {
	t.Setenv("PASTOR_SLICE_S", "60")
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.Tick(minute)
	hubtest.Eq(t, c.task(h.task)["state"], "checkin")
	hubtest.Eq(t, len(c.heard(c.Tokens[jesus], "Your slice on task "+h.task+" is used up")), 1)
	got := c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "checkin", nil))
	hubtest.Eq(t, got["task"].(M)["state"], "working")
}

func TestAPausedTaskIsReadyAgainAtItsParkDeadline(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.Tick(10 * minute)
	c.Tick(3 * 60 * minute)
	task := c.task(h.task)
	hubtest.Eq(t, task["state"], "ready")
	hubtest.Eq(t, len(c.heard(c.Tokens[jesus], "sat paused past its park deadline")), 1)
	again := c.As(jan).OK("/v1/tasks/"+h.task+"/claim", M{})
	hubtest.Eq(t, again["task"].(M)["controller"], jan)
	c.As(jan).OK("/v1/tasks/"+h.task+"/records", c.record(holding{h.task, again["claim"].(string)}, 2, jan, "checkin", nil))
	var who []any
	for _, r := range c.records(h.task) {
		who = append(who, []any{r.(M)["seq"], r.(M)["agent"]})
	}
	hubtest.Eq(t, who, []any{[]any{1.0, "hub"}, []any{2.0, jan}})
}

func TestRemovingTheControllersOwnerOrTheirAccessPausesTheTask(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jan)
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{ledger}}, c.Frontend["jesus"])
	task := c.task(h.task)
	hubtest.Eq(t, []any{task["state"], task["paused"].(M)["reason"]}, []any{"paused", "access_lost"})
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{"*"}}, c.Frontend["jesus"])
	c.As(jan).OK("/v1/tasks/"+h.task+"/resume", M{})
	c.OK("/v1/network/remove", M{"login": "jan"}, c.Owner["jesus"])
	task = c.task(h.task)
	hubtest.Eq(t, []any{task["state"], task["paused"].(M)["reason"]}, []any{"paused", "member_removed"})
	hubtest.Eq(t, len(c.records(h.task)), 2)
}

func TestAQuestionBlocksTheTaskUntilAPersonAnswers(t *testing.T) {
	t.Setenv("PASTOR_SLICE_S", "60")
	for _, sliceUsedUp := range []bool{false, true} {
		c := newTaskCase(t)
		h := c.claimed(jesus)
		if sliceUsedUp {
			c.Tick(minute)
			hubtest.Eq(t, c.task(h.task)["state"], "checkin")
		}
		asked := c.As(jesus).OK("/v1/tasks/"+h.task+"/ask", M{"claim": h.claim, "question": "Which dialect?"})
		hubtest.Eq(t, []any{asked["task"].(M)["state"], asked["task"].(M)["question"]}, []any{"blocked", "Which dialect?"})
		hubtest.Eq(t, c.As(jesus).OK("/v1/tasks/"+h.task+"/ask", M{"claim": h.claim, "question": "Which dialect?"}), asked)
		hubtest.Eq(t, len(c.heard(c.Tokens[jesus], jesus+" asks about task "+h.task+": Which dialect?")), 1)
		c.refused(409, "invalid_state", "/v1/tasks/"+h.task+"/claim", M{}, c.Tokens[jan])
		answered := c.OK("/v1/tasks/"+h.task+"/answer", M{"text": "Excel's"}, c.Owner["jesus"])
		hubtest.Eq(t, answered["task"].(M)["state"], "ready")
		hubtest.Eq(t, c.OK("/v1/tasks/"+h.task+"/answer", M{"text": "Excel's"}, c.Owner["jesus"])["task"].(M)["state"], "ready")
		said := c.As(jan).OK("/v1/threads/show", M{"thread": h.task})["messages"].([]any)
		var answers []any
		for _, m := range said {
			if m.(M)["act"] == "answer" {
				answers = append(answers, m.(M)["from"])
			}
		}
		hubtest.Eq(t, answers, []any{"jesus"})
		hubtest.Eq(t, len(c.heard(c.Tokens[jesus], "Excel's")), 1)
		c.refused(409, "invalid_state", "/v1/tasks/"+h.task+"/answer", M{"text": "late"}, c.Frontend["jan"])
	}
}

func TestAnAnswerWhileNoAgentIsLiveReachesTheThreadLater(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/ask", M{"claim": h.claim, "question": "Which quote?"})
	for _, a := range []string{jesus, jan} {
		c.As(a).OK("/v1/agents/signal", M{"signal": "session_end"})
	}
	c.OK("/v1/tasks/"+h.task+"/answer", M{"text": "Excel's"}, c.Owner["jesus"])
	c.As(jesus).OK("/v1/agents/signal", M{"signal": "session_start"})
	var from []any
	for _, m := range c.Inbox(jesus, nil) {
		if strings.Contains(m["framed"].(string), "Excel's") {
			from = append(from, m["from"])
		}
	}
	hubtest.Eq(t, from, []any{"jesus"})
}

func TestAReaderCancelsATaskAndWhoeverHeldItIsTold(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jan)
	canceled := c.OK("/v1/tasks/"+h.task+"/cancel", M{"reason": "the owner called it off"}, c.Owner["jesus"])
	hubtest.Eq(t, []any{canceled["state"], canceled["result"], canceled["controller"]}, []any{"canceled", "the owner called it off", nil})
	hubtest.Eq(t, c.As(jesus).OK("/v1/tasks/"+h.task+"/cancel", M{"reason": "again"})["state"], "canceled")
	told := c.heard(c.Tokens[jan], "Your claim on it ended")
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], "canceled by jesus (the owner called it off)") {
		t.Fatal(told[0])
	}
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/renew", M{"claim": h.claim}, c.Tokens[jan])
	c.refused(403, "forbidden", "/v1/tasks/"+h.task+"/cancel", M{"reason": "x", "by": "jan"}, c.Owner["jesus"])
	blocked := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+blocked.task+"/ask", M{"claim": blocked.claim, "question": "?"})
	c.refused(409, "invalid_state", "/v1/tasks/"+blocked.task+"/cancel", M{"reason": "x"}, c.Tokens[jan])
	ready := c.newTask(jan, "never claimed")["id"].(string)
	hubtest.Eq(t, c.As(jesus).OK("/v1/tasks/"+ready+"/cancel", M{"reason": "not needed"})["state"], "canceled")
	c.refused(409, "invalid_state", "/v1/tasks/"+ready+"/claim", M{}, c.Tokens[jan])
	paused := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+paused.task+"/records", c.record(paused, 1, jesus, "paused", nil))
	hubtest.Eq(t, c.OK("/v1/tasks/"+paused.task+"/cancel", M{"reason": "elsewhere"}, c.Frontend["jan"])["state"], "canceled")
	hubtest.Eq(t, len(c.heard(c.Tokens[jesus], "Task "+paused.task+" was canceled by jan (elsewhere)")), 1)
	hubtest.Eq(t, len(c.Events("task.canceled")), 3)
}

func TestTheParkedTasksAreListedForPeopleWhoReadTheirRepository(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "paused", nil))
	c.claimed(jan)
	parked := c.OK("/v1/tasks/parked", nil, c.Owner["jan"])["parked"].([]any)
	hubtest.Eq(t, len(parked), 1)
	hubtest.Eq(t, parked[0].(M)["id"], h.task)
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{ledger}}, c.Frontend["jesus"])
	hubtest.Eq(t, c.OK("/v1/tasks/parked", nil, c.Frontend["jan"])["parked"], []any{})
	c.refused(403, "forbidden", "/v1/tasks/parked", nil, c.Tokens[jesus])
}

// Every move a running task takes from checkin, where the slice is used up and a check-in is owed.
func TestATaskOwingACheckInTakesEveryMoveAWorkingTaskTakes(t *testing.T) {
	t.Setenv("PASTOR_SLICE_S", "60")
	moves := map[string]func(c *taskCase, h holding) string{
		"check in": func(c *taskCase, h holding) string {
			return c.As(jan).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jan, "checkin", nil))["task"].(M)["state"].(string)
		},
		"complete": func(c *taskCase, h holding) string {
			return c.As(jan).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jan, "completed", nil))["task"].(M)["state"].(string)
		},
		"ask": func(c *taskCase, h holding) string {
			return c.As(jan).OK("/v1/tasks/"+h.task+"/ask", M{"claim": h.claim, "question": "?"})["task"].(M)["state"].(string)
		},
		"pause": func(c *taskCase, h holding) string {
			return c.As(jan).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jan, "paused", nil))["task"].(M)["state"].(string)
		},
		"lease lapses": func(c *taskCase, h holding) string {
			c.Tick(5 * minute)
			return c.task(h.task)["paused"].(M)["reason"].(string)
		},
		"access lost": func(c *taskCase, h holding) string {
			c.OK("/v1/network/access", M{"login": "jan", "repos": []string{ledger}}, c.Frontend["jesus"])
			return c.task(h.task)["paused"].(M)["reason"].(string)
		},
		"member removed": func(c *taskCase, h holding) string {
			c.OK("/v1/network/remove", M{"login": "jan"}, c.Owner["jesus"])
			return c.task(h.task)["paused"].(M)["reason"].(string)
		},
		"cancel": func(c *taskCase, h holding) string {
			return c.OK("/v1/tasks/"+h.task+"/cancel", M{"reason": "no"}, c.Owner["jesus"])["state"].(string)
		},
	}
	want := map[string]string{"check in": "working", "complete": "completed", "ask": "blocked", "pause": "paused",
		"lease lapses": "lease_lapsed", "access lost": "access_lost", "member removed": "member_removed", "cancel": "canceled"}
	for name, move := range moves {
		t.Run(name, func(t *testing.T) {
			c := newTaskCase(t)
			h := c.claimed(jan)
			c.Tick(minute)
			hubtest.Eq(t, c.task(h.task)["state"], "checkin")
			hubtest.Eq(t, move(c, h), want[name])
		})
	}
}

func TestEveryTaskMoveIsStreamed(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "completed", M{"note": "done"}))
	var types []string
	for _, e := range c.Events() {
		if e.Thread == h.task && (strings.HasPrefix(e.Type, "task.") || e.Type == "record.posted") {
			types = append(types, e.Type)
		}
	}
	hubtest.Eq(t, types, []string{"task.ready", "task.claimed", "record.posted", "task.completed"})
}
