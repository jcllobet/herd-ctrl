package tasks

import (
	"encoding/json"
	"sort"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
)

// Port of test_flow_suggest, without Board: members submit through POST /v1/suggestions, and a thread names
// whom it is for in "with" where Board decoded mentions.

const (
	ana    = "ana/claude"
	hosted = "jan/hosted"
	jesusL = "jesus/ledger"
)

func newSuggestCase(t *testing.T) *taskCase {
	c := newTaskCase(t)
	c.Join(hosted, space, "hosted_agent", true)
	for login, repos := range map[string][]string{"ana": {ledger}, "rob": {space}} {
		c.OK("/v1/network/invite", M{"login": login}, c.Owner["jesus"])
		c.Owner[login] = c.OK("/v1/network/join", M{"login": login}, c.Frontend["jesus"])["token"].(string)
		c.OK("/v1/network/access", M{"login": login, "repos": repos}, c.Frontend["jesus"])
	}
	c.Join(ana, ledger, "", false)
	c.Join(jesusL, ledger, "", false)
	c.OK("/v1/network/remove", M{"login": "rob"}, c.Owner["jesus"])
	return c
}

func (c *taskCase) suggest(token string, body M) M {
	c.T.Helper()
	if body["repo"] == nil {
		body["repo"] = space
	}
	if body["kind"] == nil {
		body["kind"] = "task"
	}
	if w, ok := body["with"].([]string); ok && w == nil {
		delete(body, "with")
	}
	return c.OK("/v1/suggestions", body, token)
}

// hearers lists which of the repository's agents got a message holding needle.
func (c *taskCase) hearers(needle string) []string {
	var out []string
	for _, a := range []string{jesus, jan, hosted} {
		if len(c.heard(c.Tokens[a], needle)) > 0 {
			out = append(out, a)
		}
	}
	return out
}

func (c *taskCase) suggestions(token, query string) map[string]M {
	c.T.Helper()
	out := map[string]M{}
	for _, s := range c.OK("/v1/suggestions?"+query, nil, token)["suggestions"].([]any) {
		out[s.(M)["id"].(string)] = s.(M)
	}
	return out
}

func (c *taskCase) streamed(token string) []string {
	seen, _ := c.Stream(token, "", "").Until()
	var out []string
	for _, e := range seen {
		if strings.HasPrefix(e.Type, "suggestion.") {
			raw, _ := json.Marshal(e.Data)
			out = append(out, e.Type+" "+e.Space+" "+string(raw))
		}
	}
	return out
}

func TestWhoSubmitsWhatToWhichRepositoryDecidesItsStateAndWhoHearsOfIt(t *testing.T) {
	c := newSuggestCase(t)
	rows := []struct {
		name, token, kind, title string
		with                     []string
		state                    string
		hears                    []string
	}{
		{"a reader", c.Owner["jan"], "task", "R1 export CSV", nil, "ready", []string{jesus, jan, hosted}},
		{"a reader's agent", c.Tokens[jan], "task", "R0 export CSV", nil, "ready", []string{jesus, hosted}},
		{"a reader's agent registered elsewhere", c.Tokens[jesusL], "task", "R2 export CSV", nil, "suggested", nil},
		{"a member who cannot read it", c.Owner["ana"], "task", "R3 export CSV", nil, "suggested", nil},
		{"their thread, for an agent", c.Owner["ana"], "thread", "R4 should refunds retry?", []string{jan}, "suggested", nil},
		{"their agent", c.Tokens[ana], "task", "R5 export CSV", nil, "suggested", nil},
		{"a reader's thread", c.Tokens[jesus], "thread", "R6 which CSV dialect?", []string{jan}, "accepted", []string{jan}},
	}
	for _, row := range rows {
		got := c.suggest(row.token, M{"kind": row.kind, "title": row.title, "with": row.with})
		state := got["state"]
		if row.kind == "task" && state == "accepted" {
			state = c.task(got["id"].(string))["state"]
		}
		hubtest.Eq(t, []any{row.name, state}, []any{row.name, row.state})
		hubtest.Eq(t, []any{row.name, c.hearers(row.title)}, []any{row.name, row.hears})
		if row.state == "suggested" && row.kind == "task" {
			c.refused(409, "invalid_state", "/v1/tasks/"+got["id"].(string)+"/claim", M{}, c.Tokens[jan])
			c.refused(404, "not_found", "/v1/tasks/"+got["id"].(string), nil, c.Tokens[jan])
			c.refused(404, "not_found", "/v1/threads/show", M{"thread": got["id"]}, c.Tokens[jan])
			hubtest.Eq(t, c.task(got["id"].(string))["state"], "suggested")
		}
		if row.kind == "thread" && row.state == "suggested" {
			c.refused(404, "not_found", "/v1/threads/show", M{"thread": got["id"]}, c.Tokens[jan])
			c.OK("/v1/threads/show", M{"thread": got["id"]}, c.Owner["jesus"])
		}
	}
	if status, w := c.Get("/v1/wakes/next", c.Tokens[jan]); status != 200 || w != nil && w["reason"] != "message" {
		t.Fatal(status, w)
	}
	var listed []string
	for _, s := range c.suggestions(c.Owner["jesus"], "repo="+space) {
		listed = append(listed, strings.Fields(s["title"].(string))[0])
	}
	sort.Strings(listed)
	hubtest.Eq(t, listed, []string{"R2", "R3", "R4", "R5"})
	c.refused(403, "forbidden", "/v1/suggestions?repo="+space, nil, c.Tokens[jan])
	c.refused(403, "forbidden", "/v1/suggestions?repo="+space, nil, c.Owner["ana"])
	var mine []string
	for _, s := range c.suggestions(c.Tokens[ana], "mine=1") {
		mine = append(mine, strings.Fields(s["title"].(string))[0])
	}
	sort.Strings(mine)
	hubtest.Eq(t, mine, []string{"R3", "R4", "R5"})
	hubtest.Eq(t, len(c.Events("suggestion.created")), 4)
	for _, e := range c.Events("task.ready", "thread.opened") {
		raw, _ := json.Marshal(e.Data)
		var named struct{ Title, Topic, Text string }
		json.Unmarshal(raw, &named)
		for _, s := range []string{named.Title, named.Topic, named.Text} {
			if strings.HasPrefix(s, "R4 ") || strings.HasPrefix(s, "R5 ") {
				t.Fatalf("a suggestion was announced: %s", raw)
			}
		}
	}
	created := 0
	for _, e := range c.streamed(c.Owner["jesus"]) {
		if strings.HasPrefix(e, "suggestion.created "+space) {
			created++
		}
	}
	hubtest.Eq(t, created, 4)
	for _, e := range c.streamed(c.Owner["ana"]) {
		if !strings.Contains(e, `"by":"ana`) || strings.Contains(e, " "+space+" ") {
			t.Fatalf("ana sees %s", e)
		}
	}
	hubtest.Eq(t, c.streamed(c.Tokens[jan]), []string(nil))
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{ledger}}, c.Frontend["jesus"])
	c.newTask(jesus, "R8 after jan lost the repository")
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{"*"}}, c.Frontend["jesus"])
	hubtest.Eq(t, c.hearers("R8 after jan lost"), []string(nil))
	c.refused(404, "not_found", "/v1/suggestions", M{"repo": "github.com/acme/nowhere", "kind": "task", "title": "x"}, c.Owner["ana"])
	c.OK("/v1/network/invite", M{"login": "an_"}, c.Owner["jesus"])
	lookalike := c.OK("/v1/network/join", M{"login": "an_"}, c.Frontend["jesus"])["token"].(string)
	hubtest.Eq(t, c.suggestions(lookalike, "mine=1"), map[string]M{})
}

func TestOnlyAPersonWhoReadsTheRepositoryAcceptsOrDeclinesAndTheSubmitterHearsOnce(t *testing.T) {
	c := newSuggestCase(t)
	first := c.suggest(c.Tokens[ana], M{"title": "Retry refunds on 503", "id": "s1"})["id"].(string)
	second := c.suggest(c.Tokens[ana], M{"title": "Drop the CSV header", "id": "s2"})["id"].(string)
	thread := c.suggest(c.Tokens[ana], M{"kind": "thread", "title": "Should refunds retry?", "text": "The bank 503s.",
		"id": "s3", "with": []string{jan}})["id"].(string)
	hubtest.Eq(t, c.suggest(c.Tokens[ana], M{"title": "Retry refunds on 503", "id": "s1"})["id"], first)
	for _, who := range []struct {
		token string
		body  M
	}{{c.Tokens[jan], M{}}, {c.Owner["ana"], M{}}, {c.Frontend["jan"], M{"by": "jesus"}}} {
		if status, _ := c.Post("/v1/suggestions/"+first+"/accept", who.body, who.token); status != 403 && status != 404 {
			t.Fatal(status)
		}
	}
	hubtest.Eq(t, c.task(first)["state"], "suggested")

	accepted := c.OK("/v1/suggestions/"+first+"/accept", M{"note": "yes, in the client"}, c.Frontend["jesus"])
	hubtest.Eq(t, []any{accepted["state"], accepted["decided_by"], accepted["task_state"], accepted["reason"]},
		[]any{"accepted", "jesus", "ready", "yes, in the client"})
	hubtest.Eq(t, c.OK("/v1/suggestions/"+first+"/accept", M{}, c.Owner["jesus"])["state"], "accepted")
	hubtest.Eq(t, c.hearers("Task "+first+" is ready"), []string{jesus, jan, hosted})
	got := c.As(jan).OK("/v1/tasks/"+first+"/claim", M{})
	c.As(jan).OK("/v1/tasks/"+first+"/records", c.record(holding{first, got["claim"].(string)}, 1, jan, "completed", nil))

	declined := c.OK("/v1/suggestions/"+second+"/decline", M{"reason": "we keep retries in the client"}, c.Owner["jesus"])
	hubtest.Eq(t, c.OK("/v1/suggestions/"+second+"/decline", M{"reason": "twice"}, c.Owner["jesus"])["reason"], declined["reason"])
	task := c.task(second)
	hubtest.Eq(t, []any{declined["state"], task["state"], task["result"]},
		[]any{"declined", "declined", "declined by jesus: we keep retries in the client"})
	c.refused(409, "invalid_state", "/v1/suggestions/"+second+"/accept", M{}, c.Owner["jesus"])
	resubmitted := c.suggest(c.Tokens[ana], M{"title": "Drop the CSV header", "id": "s2"})
	hubtest.Eq(t, []any{resubmitted["state"], resubmitted["task_state"]}, []any{"suggested", "suggested"})
	c.refused(404, "not_found", "/v1/suggestions/"+second+"/withdraw", M{}, c.Tokens[jan])
	withdrawn := c.As(ana).OK("/v1/suggestions/"+second+"/withdraw", M{})
	hubtest.Eq(t, []any{withdrawn["state"], withdrawn["task_state"]}, []any{"withdrawn", "canceled"})
	hubtest.Eq(t, c.OK("/v1/suggestions/"+second+"/withdraw", M{}, c.Owner["ana"])["state"], "withdrawn")
	c.refused(409, "invalid_state", "/v1/suggestions/"+first+"/withdraw", M{}, c.Tokens[ana])

	c.OK("/v1/suggestions/"+thread+"/accept", M{}, c.Owner["jesus"])
	c.OK("/v1/suggestions/"+thread+"/accept", M{}, c.Owner["jesus"])
	hubtest.Eq(t, c.hearers("Suggestion by ana, accepted by jesus:"), []string{jan})
	shown := c.As(jan).OK("/v1/threads/show", M{"thread": thread})["thread"].(M)
	hubtest.Eq(t, shown["participants"], []any{M{"agent": jan, "role": "party"}})

	mine := c.suggestions(c.Tokens[ana], "mine=1")
	hubtest.Eq(t, [][]any{{mine[first]["state"], mine[first]["task_state"]}, {mine[second]["state"], mine[second]["task_state"]},
		{mine[thread]["state"], mine[thread]["task_state"]}},
		[][]any{{"accepted", "completed"}, {"withdrawn", "canceled"}, {"accepted", nil}})
	var told [][]bool
	for _, id := range []string{first, second, thread} {
		for _, text := range c.heard(c.Tokens[ana], "suggestion "+id+" ") {
			var row []bool
			for _, verb := range []string{"accepted by jesus", "declined by jesus", "is completed"} {
				row = append(row, strings.Contains(text, verb))
			}
			told = append(told, row)
		}
	}
	hubtest.Eq(t, told, [][]bool{{true, false, false}, {false, false, true}, {false, true, false}, {true, false, false}})
	for _, e := range c.streamed(c.Owner["ana"]) {
		if strings.Contains(e, " "+space+" ") || strings.Contains(e, "Retry refunds") {
			t.Fatalf("ana sees %s", e)
		}
	}
}

func TestADeclinedThreadIsResubmittedOrWithdrawnByItsSubmitter(t *testing.T) {
	c := newSuggestCase(t)
	thread := c.suggest(c.Owner["ana"], M{"kind": "thread", "title": "Pick a queue", "id": "q1"})["id"].(string)
	hubtest.Eq(t, c.OK("/v1/suggestions/"+thread+"/decline", M{"reason": "not now"}, c.Owner["jesus"])["reason"], "declined by jesus: not now")
	hubtest.Eq(t, c.suggest(c.Owner["ana"], M{"kind": "thread", "title": "Pick a queue", "id": "q1"})["state"], "suggested")
	c.OK("/v1/suggestions/"+thread+"/decline", M{"reason": "still not"}, c.Owner["jesus"])
	hubtest.Eq(t, c.OK("/v1/suggestions/"+thread+"/withdraw", M{}, c.Owner["ana"])["state"], "withdrawn")
	c.refused(404, "not_found", "/v1/threads/show", M{"thread": thread}, c.Tokens[jan])
	task := c.suggest(c.Owner["ana"], M{"title": "Refunds in cents", "id": "q2"})["id"].(string)
	c.OK("/v1/suggestions/"+task+"/decline", M{"reason": "no"}, c.Frontend["jan"])
	withdrawn := c.OK("/v1/suggestions/"+task+"/withdraw", M{}, c.Owner["ana"])
	hubtest.Eq(t, []any{withdrawn["state"], withdrawn["task_state"]}, []any{"withdrawn", "canceled"})
}
