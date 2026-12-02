package components

import (
	"net/url"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
)

// The whole handoff story over HTTP, every component wired: Jesús's agent runs out of usage halfway through a
// task, and Jan's takeover session finishes it on Jan's usage, with the region Jesús's agent held.
func TestAPausedTaskMovesToATeammatesAgentWithItsIntentAndIsFinishedThere(t *testing.T) {
	const (
		start   = 1_800_000_000_000
		jesusAg = "jesus/claude-code#a1"
		janAg   = "jan/claude-code#tk1"
	)
	h := hubtest.NewCase(t, start, nil, Register)
	refused := func(status int, code, path string, body any, token string) {
		t.Helper()
		got, out := h.Post(path, body, token)
		hubtest.Eq(t, []any{got, out["error"]}, []any{status, code})
	}

	// Both founders are members who read every repository; Jesús turns token sharing on and Jan allows takeovers.
	for _, owner := range []string{"jesus", "jan"} {
		hubtest.Eq(t, h.Scalar(`SELECT state FROM members WHERE login = ?`, owner), "member")
	}
	if status, out := h.Put("/v1/network/settings", M{"token_sharing": "on"}, h.Owner["jesus"]); status != 200 {
		t.Fatal(out)
	}
	if status, out := h.Put("/v1/network/me/handoffs", M{"take": "on", "sessions": "on"}, h.Owner["jan"]); status != 200 {
		t.Fatal(out)
	}
	h.JoinCard(M{"agent": jesusAg, "space": repo, "kind": "local_harness", "harness": "claude-code"}, true)
	h.JoinCard(M{"agent": janAg, "space": repo, "kind": "local_harness", "harness": "claude-code", "takeover": true}, true)

	// Jesús's agent claims a task and the region it edits, nears its limit, checks in and pauses.
	task := h.As(jesusAg).OK("/v1/tasks", M{"text": "Let refunds carry a reason"})["id"].(string)
	first := h.As(jesusAg).OK("/v1/tasks/"+task+"/claim", M{})["claim"].(string)
	edits := []M{{"file": "src/payments.py", "regions": []string{"refund"}}}
	hubtest.Eq(t, h.As(jesusAg).OK("/v1/intents/request", M{"task": task, "claim": first, "edits": edits})["granted"], true)
	resets := int64(start + 3*60*60*1000)
	h.As(jesusAg).OK("/v1/agents/"+url.PathEscape(jesusAg)+"/usage", M{"state": "low", "utilization": 0.92, "window": "five_hour",
		"resets_at_ms": resets, "source": "status_line"})
	record := func(seq int, agent, kind string, extra M) M {
		return hubtest.Record(task, repo, seq, agent, kind, extra)
	}
	h.As(jesusAg).OK("/v1/tasks/"+task+"/records", M{"claim": first, "record": record(1, jesusAg, "checkin", nil)})
	paused := h.As(jesusAg).OK("/v1/tasks/"+task+"/records", M{"claim": first,
		"record": record(2, jesusAg, "paused", M{"reason": "usage_low", "resets_at_ms": resets})})
	hubtest.Eq(t, []any{paused["task"].(M)["state"], paused["task"].(M)["paused"].(M)["reason"]}, []any{"paused", "usage_low"})

	// The watcher offers it to Jan's agent, which waits out Jesús's veto window.
	h.Tick(0)
	shown := h.OK("/v1/tasks/"+task, nil, h.Owner["jesus"])
	offer := shown["handoff"].(M)
	hubtest.Eq(t, []any{shown["state"], offer["agent"], offer["opens_ms"]}, []any{"offered", janAg, float64(start + 120_000)})
	card := h.Events("handoff.offered")[0].Data
	hubtest.Eq(t, []any{card["give"], card["reason"], card["usage"]}, []any{"window", "usage_low", "at 92% of its 5-hour window, resets 11:00 UTC"})
	hubtest.Eq(t, h.As(janAg).OK("/v1/handoffs/next", nil), M(nil))
	refused(409, "invalid_state", "/v1/handoffs/"+offer["id"].(string)+"/claim", M{}, h.Tokens[janAg])

	h.Clock.Advance(121_000)
	h.As(janAg).OK("/v1/agents/signal", M{"signal": "heartbeat"})
	h.Tick(0)
	next := h.As(janAg).OK("/v1/handoffs/next", nil)
	hubtest.Eq(t, []any{next["handoff"], next["task"], next["record_seq"]}, []any{offer["id"], task, 2.0})
	taken := h.As(janAg).OK("/v1/handoffs/"+offer["id"].(string)+"/claim", M{})
	hubtest.Eq(t, []any{taken["task"].(M)["state"], taken["task"].(M)["controller"]}, []any{"working", janAg})
	claim := taken["claim"].(string)

	// The region moves with the task; Jesús's agent may no longer edit it.
	var moved []any
	for _, e := range h.Events("intent.moved") {
		moved = append(moved, []any{e.Data["file"], e.Data["region"], e.Data["holder"]})
	}
	hubtest.Eq(t, moved, []any{[]any{"src/payments.py", "refund", janAg}})
	refused(409, "task_moved", "/v1/intents/request", M{"task": task, "claim": first, "edits": edits}, h.Tokens[jesusAg])
	blocked := h.As(jesusAg).OK("/v1/intents/check", M{"edits": edits, "former": []string{task}})["blocked"].([]any)
	var said []any
	for _, b := range blocked {
		said = append(said, []any{b.(M)["holder"].(M)["agent"], b.(M)["moved"]})
	}
	hubtest.Eq(t, said, []any{[]any{janAg, nil}, []any{janAg, "task " + task + " moved to " + janAg}})
	hubtest.Eq(t, h.As(janAg).OK("/v1/intents/request", M{"task": task, "claim": claim, "edits": edits})["granted"], true)
	started := h.Events("takeover.started")[0].Data
	hubtest.Eq(t, []any{started["taker"], started["from"], started["today"]}, []any{"jan", "jesus", 1.0})

	// Jan's agent finishes the task with its record; the takeover ends and the region is freed.
	done := h.As(janAg).OK("/v1/tasks/"+task+"/records", M{"claim": claim, "result": "refunds carry a reason",
		"record": record(3, janAg, "completed", nil)})
	hubtest.Eq(t, []any{done["task"].(M)["state"], done["task"].(M)["result"]}, []any{"completed", "refunds carry a reason"})
	var kept []any
	for _, r := range h.OK("/v1/tasks/"+task+"/records", nil, h.Owner["jesus"])["records"].([]any) {
		kept = append(kept, []any{r.(M)["agent"], r.(M)["kind"]})
	}
	hubtest.Eq(t, kept, []any{[]any{jesusAg, "checkin"}, []any{jesusAg, "paused"}, []any{janAg, "completed"}})
	hubtest.Eq(t, h.OK("/v1/network/me/takeovers", nil, h.Owner["jan"])["takeovers"].([]any)[0].(M)["state"], "complete")
	freed := h.Events("intent.freed")
	hubtest.Eq(t, freed[len(freed)-1].Data["task"], task)
}
