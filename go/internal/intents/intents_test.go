package intents

import (
	"sort"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/regions"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

// Ports of test_intents, and the hub's side of test_flow_file_intent and test_flow_mainline (the daemon's
// hooks and git work come with the daemon).

type M = hubtest.M

const (
	space  = "github.com/acme/payments"
	jesus  = "jesus/claude"
	jan    = "jan/claude"
	file   = "src/payments.py"
	sha    = "9f2c1e0a9f2c1e0a9f2c1e0a9f2c1e0a9f2c1e0a"
	start  = 1_800_000_000_000
	parkMS = 1000
)

func TestMain(m *testing.M) { hubtest.CoverCharts(m, "intent") }

type intentCase struct{ *hubtest.Case }

type held struct{ task, claim string }

func newIntentCase(t *testing.T) *intentCase {
	t.Setenv("PASTOR_PARK_S", "1")
	c := &intentCase{hubtest.NewCase(t, start, nil, registry.Register, network.Register, delivery.Register, tasks.Register, Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	return c
}

func (c *intentCase) claimed(agent, title string) held {
	c.T.Helper()
	id := c.As(agent).OK("/v1/tasks", M{"text": title})["id"].(string)
	return held{id, c.As(agent).OK("/v1/tasks/"+id+"/claim", M{})["claim"].(string)}
}

func (c *intentCase) ask(agent string, h held, f string, regions ...string) (int, M) {
	return c.As(agent).Post("/v1/intents/request", M{"task": h.task, "claim": h.claim, "edits": []M{{"file": f, "regions": regions}}})
}

func (c *intentCase) granted(agent string, h held, f string, regions ...string) bool {
	c.T.Helper()
	status, out := c.ask(agent, h, f, regions...)
	if status != 200 {
		c.T.Fatalf("%d %v", status, out)
	}
	return out["granted"].(bool)
}

func (c *intentCase) live() [][]any {
	c.T.Helper()
	var out [][]any
	for _, i := range c.As(jesus).OK("/v1/intents?repo="+space, nil)["intents"].([]any) {
		v := i.(M)
		out = append(out, []any{v["region"], v["state"], v["holder"]})
	}
	return out
}

func (c *intentCase) record(agent string, h held, seq int, kind string) {
	c.T.Helper()
	c.As(agent).OK("/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": hubtest.Record(h.task, space, seq, agent, kind, nil)})
}

func (c *intentCase) pastParkDeadline() { c.Tick(parkMS + 500) }

func (c *intentCase) refused(status int, code, path string, body M, token string) M {
	c.T.Helper()
	got, out := c.Post(path, body, token)
	if got != status || out["error"] != code {
		c.T.Fatalf("%s: want %d %s, got %d %v", path, status, code, got, out)
	}
	return out
}

func set(rows [][]any) [][]any {
	sort.Slice(rows, func(i, j int) bool { return rows[i][0].(string) < rows[j][0].(string) })
	return rows
}

func TestAnIntentIsHeldParkedMovedReleasedAndFreedAlongItsChart(t *testing.T) {
	c := newIntentCase(t)
	h := c.claimed(jesus, "Add the refunds CSV export")
	hubtest.Eq(t, c.granted(jesus, h, file, "refund", "export"), true)
	c.record(jesus, h, 1, "paused")
	hubtest.Eq(t, set(c.live()), [][]any{{"export", "parked", jesus}, {"refund", "parked", jesus}})
	again := held{h.task, c.As(jesus).OK("/v1/tasks/"+h.task+"/resume", M{})["claim"].(string)}
	hubtest.Eq(t, set(c.live()), [][]any{{"export", "held", jesus}, {"refund", "held", jesus}})
	c.As(jesus).OK("/v1/intents/release", M{"task": h.task, "claim": again.claim, "commit": sha, "intents": []M{{"file": file, "region": "refund"}}})
	hubtest.Eq(t, c.live(), [][]any{{"export", "held", jesus}})
	c.record(jesus, again, 2, "completed")
	hubtest.Eq(t, c.live(), [][]any(nil))
	other := c.claimed(jan, "Refunds in cents")
	c.granted(jan, other, file, "refund")
	c.record(jan, other, 1, "paused")
	c.pastParkDeadline()
	hubtest.Eq(t, c.live(), [][]any(nil))
	dropped := c.claimed(jan, "Refund fees")
	c.granted(jan, dropped, file, "refund")
	c.OK("/v1/tasks/"+dropped.task+"/cancel", M{"reason": "not needed"}, c.Owner["jan"])
	hubtest.Eq(t, c.live(), [][]any(nil))
	stopped := c.claimed(jan, "Refund tax")
	c.granted(jan, stopped, file, "refund")
	c.record(jan, stopped, 1, "paused")
	c.OK("/v1/tasks/"+stopped.task+"/cancel", M{"reason": "not needed"}, c.Owner["jan"])
	hubtest.Eq(t, c.live(), [][]any(nil))
	var walked [][]any
	for _, e := range c.Events() {
		if strings.HasPrefix(e.Type, "intent.") {
			walked = append(walked, []any{e.Type, e.Data["region"], e.Data["state"]})
		}
	}
	hubtest.Eq(t, walked, [][]any{
		{"intent.granted", "refund", "held"}, {"intent.granted", "export", "held"},
		{"intent.parked", "refund", "parked"}, {"intent.parked", "export", "parked"},
		{"intent.moved", "refund", "held"}, {"intent.moved", "export", "held"},
		{"intent.released", "refund", "released"}, {"intent.freed", "export", "freed"},
		{"intent.granted", "refund", "held"}, {"intent.parked", "refund", "parked"}, {"intent.freed", "refund", "freed"},
		{"intent.granted", "refund", "held"}, {"intent.freed", "refund", "freed"},
		{"intent.granted", "refund", "held"}, {"intent.parked", "refund", "parked"}, {"intent.freed", "refund", "freed"}})
	released := c.Events("intent.released")[0]
	hubtest.Eq(t, []any{released.Thread, released.Data["commit"]}, []any{h.task, sha})
}

// Landing is a fact about the repository, not about the holder's session: the agent that paused the task
// releases its parked regions with the commit that carried them, and holds no claim to do it.
func TestAParkedRegionIsReleasedWhenItsChangeIsOnMain(t *testing.T) {
	c := newIntentCase(t)
	h := c.claimed(jesus, "Add the refunds CSV export")
	c.granted(jesus, h, file, "refund", "export")
	c.record(jesus, h, 1, "paused")
	other := c.claimed(jan, "Refunds in cents")
	hubtest.Eq(t, c.granted(jan, other, file, "refund"), false)
	freed := c.As(jesus).OK("/v1/intents/release", M{"task": h.task, "commit": sha, "intents": []M{{"file": file, "region": "refund"}}})
	hubtest.Eq(t, freed["released"], []any{file + "#refund"})
	hubtest.Eq(t, c.live(), [][]any{{"export", "parked", jesus}})
	hubtest.Eq(t, c.granted(jan, other, file, "refund"), true)
	released := c.Events("intent.released")[0]
	hubtest.Eq(t, []any{released.Data["region"], released.Data["commit"]}, []any{"refund", sha})
	c.refused(409, "task_moved", "/v1/intents/release", M{"task": h.task, "commit": sha,
		"intents": []M{{"file": file, "region": "export"}}}, c.Tokens[jan])
	live := c.claimed(jesus, "Refund fees")
	c.granted(jesus, live, file, "helper")
	c.refused(409, "claim_lost", "/v1/intents/release", M{"task": live.task, "commit": sha,
		"intents": []M{{"file": file, "region": "helper"}}}, c.Tokens[jesus])
}

// The owner's next session resumes the paused task, and its parked regions follow to it.
func TestParkedRegionsFollowTheTaskToItsOwnersNextSession(t *testing.T) {
	c := newIntentCase(t)
	const next = "jesus/codex#s2"
	c.JoinCard(M{"agent": next, "space": space, "kind": "local_harness", "harness": "codex"}, true)
	h := c.claimed(jesus, "Add the refunds CSV export")
	c.granted(jesus, h, file, "refund")
	c.record(jesus, h, 1, "paused")
	hubtest.Eq(t, c.live(), [][]any{{"refund", "parked", jesus}})
	again := held{h.task, c.As(next).OK("/v1/tasks/"+h.task+"/resume", M{})["claim"].(string)}
	hubtest.Eq(t, c.live(), [][]any{{"refund", "held", next}})
	hubtest.Eq(t, c.granted(next, again, file, "refund"), true)
}

func TestEachRequestIsGrantedOrDeniedWithTheHoldersNote(t *testing.T) {
	c := newIntentCase(t)
	je, ja := c.claimed(jesus, "Add the refunds CSV export"), c.claimed(jan, "Refunds in cents")
	for _, step := range []struct {
		name    string
		agent   string
		h       held
		regions []string
		granted bool
		// How many parts of the file the denial names: one when the asked region is the held one itself.
		named int
	}{
		{"jesus takes refund", jesus, je, []string{"refund", "Cart"}, true, 0},
		{"jesus asks again", jesus, je, []string{"refund"}, true, 0},
		{"jan asks for the same function", jan, ja, []string{"refund"}, false, 1},
		{"jan asks for another function", jan, ja, []string{"export"}, true, 0},
		{"jan asks for a method inside jesus's class", jan, ja, []string{"Cart.total"}, false, 2},
		{"jan asks for the whole file", jan, ja, []string{"*"}, false, 2},
		{"jan asks for the module code", jan, ja, []string{"<module>"}, true, 0},
	} {
		status, out := c.ask(step.agent, step.h, file, step.regions...)
		hubtest.Eq(t, []any{step.name, status, out["granted"]}, []any{step.name, 200, step.granted})
		if !step.granted {
			holder := out["holder"].(M)
			hubtest.Eq(t, []any{holder["task"], holder["agent"]}, []any{je.task, jesus})
			reason := out["reason"].(string)
			if !strings.Contains(reason, `"Add the refunds CSV export"`) {
				t.Fatal(reason)
			}
			hubtest.Eq(t, []any{step.name, strings.Count(reason, file+"#")}, []any{step.name, step.named})
		}
	}
	for _, limit := range []*int{&taskRegions, &taskRegionsPerMinute} {
		was := *limit
		*limit = 3
		status, out := c.ask(jan, ja, file, "a1", "a2")
		*limit = was
		hubtest.Eq(t, []any{status, out["error"]}, []any{409, "invalid_state"})
	}
	denied := c.Events("intent.denied")[0]
	hubtest.Eq(t, []any{denied.Data["task"], denied.Data["agent"], denied.Data["holder"].(M)["task"], denied.Data["holder"].(M)["note"], denied.Thread},
		[]any{ja.task, jan, je.task, "Add the refunds CSV export", je.task})
	checked := c.As(jan).OK("/v1/intents/check", M{"edits": []M{{"file": file, "regions": []string{"refund", "helper"}}}})
	hubtest.Eq(t, len(checked["blocked"].([]any)), 1)
	hubtest.Eq(t, checked["blocked"].([]any)[0].(M)["region"], "refund")
	c.record(jesus, je, 1, "paused")
	hubtest.Eq(t, c.granted(jan, ja, file, "refund"), false)
	c.pastParkDeadline()
	hubtest.Eq(t, c.granted(jan, ja, file, "refund"), true)
	moved := c.As(jan).OK("/v1/tasks/"+je.task+"/claim", M{})["claim"].(string)
	status, out := c.ask(jesus, je, file, "Cart")
	hubtest.Eq(t, []any{status, out["error"], out["message"]}, []any{409, "task_moved", "task " + je.task + " moved to " + jan})
	c.refused(409, "task_moved", "/v1/intents/release", M{"task": je.task, "claim": je.claim, "commit": sha,
		"intents": []M{{"file": file, "region": "refund"}}}, c.Tokens[jesus])
	checked = c.As(jesus).OK("/v1/intents/check", M{"edits": []M{{"file": file, "regions": []string{"Cart"}}},
		"tasks": []M{{"task": je.task, "claim": je.claim}}})
	var why []any
	for _, b := range checked["blocked"].([]any) {
		why = append(why, b.(M)["moved"])
	}
	hubtest.Eq(t, why, []any{"task " + je.task + " moved to " + jan})
	hubtest.Eq(t, c.granted(jan, held{je.task, moved}, file, "Cart"), true)
	c.As(jan).OK("/v1/intents/release", M{"task": ja.task, "claim": ja.claim, "commit": sha, "intents": []M{{"file": file, "region": "export"}}})
	status, out = c.ask(jan, held{je.task, moved}, file, "export")
	hubtest.Eq(t, []any{status, out["granted"], out["landed"]}, []any{200, true, M{file: []any{sha}}})
	release := M{"task": ja.task, "claim": ja.claim, "intents": []M{{"file": file, "region": "Cart"}}}
	release["commit"] = strings.Repeat("z", 40)
	c.refused(400, "invalid_input", "/v1/intents/release", release, c.Tokens[jan])
	release["commit"] = sha
	hubtest.Eq(t, c.As(jan).OK("/v1/intents/release", release)["released"], []any{})
	outsider := c.Register("jan", "jan/elsewhere", "github.com/acme/ledger", "")
	c.refused(404, "not_found", "/v1/intents/request", M{"task": ja.task, "claim": ja.claim, "edits": []M{{"file": file, "regions": []string{"helper"}}}}, outsider)
	c.refused(400, "invalid_input", "/v1/intents/request", M{"task": ja.task, "claim": ja.claim, "edits": []M{{"file": "../x.py", "regions": []string{"*"}}}}, c.Tokens[jan])
	c.refused(400, "invalid_input", "/v1/intents/request", M{"task": ja.task, "claim": ja.claim, "edits": []M{{"file": file, "regions": []string{"not a symbol"}}}}, c.Tokens[jan])
}

func TestATaskWaitingForAPersonKeepsItsRegionsParkedForTheParkTimeThenFreesThem(t *testing.T) {
	c := newIntentCase(t)
	h, other := c.claimed(jesus, "Add the refunds CSV export"), c.claimed(jan, "Refunds in cents")
	c.granted(jesus, h, file, "refund")
	c.As(jesus).OK("/v1/tasks/"+h.task+"/ask", M{"claim": h.claim, "question": "Refund in cents?"})
	c.Clock.Advance(600)
	c.OK("/v1/tasks/"+h.task+"/answer", M{"text": "yes"}, c.Owner["jesus"])
	c.Tick(600)
	hubtest.Eq(t, c.granted(jan, other, file, "refund"), false)
	taken := c.As(jan).OK("/v1/tasks/"+h.task+"/claim", M{})["claim"].(string)
	hubtest.Eq(t, c.live(), [][]any{{"refund", "held", jan}})
	c.As(jan).OK("/v1/tasks/"+h.task+"/ask", M{"claim": taken, "question": "And in euros?"})
	c.pastParkDeadline()
	hubtest.Eq(t, c.live(), [][]any(nil))
	var told []string
	for _, e := range c.Events("message.sent") {
		if text, _ := e.Data["text"].(string); strings.Contains(text, "park time") {
			told = append(told, text)
		}
	}
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], "waited for a person's answer") || !strings.Contains(told[0], file+"#refund") {
		t.Fatal(told[0])
	}
}

// A parked region has no agent that could settle the overlap, so the requester learns what frees it and the
// person whose paused task holds it is told, once, that an agent is waiting.
func TestADenialByAParkedRegionTellsTheHoldersPerson(t *testing.T) {
	c := newIntentCase(t)
	h := c.claimed(jesus, "Refund retries")
	c.granted(jesus, h, file, "refund")
	c.record(jesus, h, 1, "paused")
	other := c.claimed(jan, "Refunds in cents")
	for i := 0; i < 2; i++ {
		_, out := c.ask(jan, other, file, "refund")
		reason, _ := out["reason"].(string)
		if !strings.Contains(reason, "whose session stopped") || !strings.Contains(reason, "told jesus") {
			t.Fatalf("reason %q", reason)
		}
		if out["coordination"] != nil {
			t.Fatalf("a coordination with a holder that cannot answer: %v", out)
		}
	}
	var told []string
	for _, e := range c.Events("message.sent") {
		if text, _ := e.Data["text"].(string); strings.Contains(text, "wants "+file+"#refund") {
			told = append(told, text)
		}
	}
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], jan) || !strings.Contains(told[0], h.task) {
		t.Fatal(told[0])
	}
}

// test_flow_file_intent: an edit of a file nobody parsed takes the whole file, and a former controller learns
// its task moved.
func TestEachEditAsksForItsRegionAndTheDenialNamesTheHolder(t *testing.T) {
	c := newIntentCase(t)
	first, second := c.claimed(jesus, "Task for s-a"), c.claimed(jan, "Task for s-b")
	hubtest.Eq(t, c.granted(jan, second, "README.md", "*"), true)
	status, out := c.ask(jesus, first, "README.md", "*")
	hubtest.Eq(t, status, 200)
	want := "Pastor: README.md#* is held by task " + second.task + ` "Task for s-b" (` + jan + ")"
	if !strings.HasPrefix(out["reason"].(string), want) {
		t.Fatalf("%s\nwant prefix %s", out["reason"], want)
	}
	c.record(jan, second, 1, "paused")
	status, out = c.ask(jesus, first, "README.md", "*")
	if !strings.Contains(out["reason"].(string), "parked on task "+second.task) {
		t.Fatal(out)
	}
	c.pastParkDeadline()
	c.As(jesus).OK("/v1/tasks/"+second.task+"/claim", M{})
	for i := 0; i < 2; i++ {
		status, out = c.ask(jan, second, file, "refund")
		hubtest.Eq(t, []any{status, out["message"]}, []any{409, "task " + second.task + " moved to " + jesus})
	}
	c.refused(409, "claim_lost", "/v1/intents/request", M{"task": first.task, "claim": "tc_wrong", "edits": []M{{"file": file, "regions": []string{"*"}}}}, c.Tokens[jesus])
}

// test_flow_mainline: a region is released only with the commit on origin/main, the next holder is told which
// commits to pull first, and a former controller's work stays blocked for it.
func TestAReleasedRegionTellsTheNextHolderWhichCommitsToPull(t *testing.T) {
	c := newIntentCase(t)
	task := c.claimed(jesus, "Refund negates")
	c.granted(jesus, task, file, "refund")
	c.refused(400, "invalid_input", "/v1/intents/release", M{"task": task.task, "claim": task.claim, "commit": "4b7d2a91",
		"intents": []M{{"file": file, "region": "refund"}}}, c.Tokens[jesus])
	firstSHA, secondSHA := strings.Repeat("a", 40), strings.Repeat("b", 64)
	c.As(jesus).OK("/v1/intents/release", M{"task": task.task, "claim": task.claim, "commit": firstSHA, "intents": []M{{"file": file, "region": "refund"}}})
	c.granted(jesus, task, file, "refund")
	c.Clock.Advance(1)
	c.As(jesus).OK("/v1/intents/release", M{"task": task.task, "claim": task.claim, "commit": secondSHA, "intents": []M{{"file": file, "region": "refund"}}})
	c.record(jesus, task, 1, "completed")
	cents := c.claimed(jan, "Refund in cents")
	_, out := c.ask(jan, cents, file, "refund")
	hubtest.Eq(t, out["landed"], M{file: []any{secondSHA, firstSHA}})
	moving := c.claimed(jesus, "Refund in euros")
	c.granted(jesus, moving, file, "helper")
	c.record(jesus, moving, 1, "paused")
	c.pastParkDeadline()
	c.As(jan).OK("/v1/tasks/"+moving.task+"/claim", M{})
	checked := c.As(jesus).OK("/v1/intents/check", M{"edits": []M{{"file": file, "regions": []string{"helper"}}}, "former": []string{moving.task}})
	hubtest.Eq(t, checked["blocked"].([]any)[0].(M)["holder"].(M)["state"], "moved")
	listed := c.OK("/v1/intents?repo="+space+"&task="+cents.task, nil, c.Owner["jesus"])["intents"].([]any)
	hubtest.Eq(t, len(listed), 1)
	hubtest.Eq(t, c.OK("/v1/intents", nil, c.Owner["jesus"])["intents"], []any{})
}

// The laptop names the regions of an edit; the hub must grant every name it can name, since one validator
// decides for both halves.
func TestTheHubGrantsEveryRegionTheLaptopNames(t *testing.T) {
	c := newIntentCase(t)
	h := c.claimed(jesus, "Rename the helpers")
	for _, name := range []string{"refund", "café", strings.Repeat("é", 150)} {
		before := "def " + name + "(x):\n    return x\n"
		after := "def " + name + "(x):\n    return x + 1\n"
		named := regions.Regions(file, &before, &after)
		hubtest.Eq(t, named, []string{name})
		status, out := c.ask(jesus, h, file, named...)
		hubtest.Eq(t, []any{name, status, out["granted"]}, []any{name, 200, true})
	}
}

func TestRegionsAndFiles(t *testing.T) {
	var many []*row
	for i := 0; i < 40; i++ {
		many = append(many, &row{File: "src/payments.py", Region: "fn" + strings.Repeat("x", i%3)})
	}
	text := label(many)
	if len(text) > labelMax || !strings.HasSuffix(text, "more") {
		t.Fatal(text)
	}
}
