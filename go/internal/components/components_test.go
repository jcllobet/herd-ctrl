package components

import (
	"encoding/json"
	"net/url"
	"reflect"
	"slices"
	"sort"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// The access matrix of the reference's test_network, over every route the hub serves. A component that adds
// a route must add it here, so no route is left unchecked.

type M = hubtest.M

const (
	repo   = "github.com/acme/payments"
	other  = "github.com/acme/ledger"
	secret = "POST-REMOVAL-SECRET-GOAL"
)

type call struct {
	path string
	body any // nil for GET
}

func send(h *hubtest.Hub, c call, token string) (int, []byte) {
	if c.body == nil {
		return h.Call("GET", c.path, nil, token)
	}
	return h.Call("POST", c.path, c.body, token)
}

func routeKeys(h *hub.Hub, keep func(*hub.Route) bool) []string {
	var out []string
	for _, r := range h.Routes() {
		if keep(r) {
			out = append(out, r.Method+" "+r.Path)
		}
	}
	sort.Strings(out)
	return out
}

func TestNoRouteServesARepositoryToAMemberWhoLostIt(t *testing.T) {
	h := hubtest.Start(t, nil, Register)
	h.OK("/v1/network/access", M{"login": "jan", "repos": []string{repo, other}}, h.Frontend["jesus"])
	jesusTok := h.Register("jesus", "jesus/a#led", other, "")
	janTok := h.Register("jan", "jan/a#led", other, "")
	h.Register("jan", "jan/grok", other, "hosted_agent")
	for _, tok := range []string{jesusTok, janTok} {
		h.OK("/v1/agents/signal", M{"signal": "session_start"}, tok)
	}
	opened := h.OK("/v1/threads/open", M{"app": "chat", "topic": secret, "with": []string{"jan/a#led"}}, jesusTok)
	thread := opened["thread"].(M)["id"]
	h.OK("/v1/send", M{"id": "01LEDGERMSG", "from": "jesus/a#led", "to": []M{{"kind": "agent", "id": "jan/a#led"}},
		"act": "say", "text": secret}, jesusTok)
	wake := h.OK("/v1/wakes/next", nil, janTok)["wake"].(string)
	ask := h.OK("/v1/ask", M{"id": "q-led", "to": "jan/a#led", "question": secret}, jesusTok)["ask"].(string)
	task := "/v1/tasks/" + h.OK("/v1/tasks", M{"text": secret}, jesusTok)["id"].(string)
	discussed := h.OK("/v1/threads/open", M{"app": "discuss", "topic": secret, "with": []string{"jan/a#led"}}, jesusTok)
	decision := discussed["decision"].(M)["id"]
	debated := discussed["thread"].(M)["id"]
	coordination := "/v1/coordinations/" + clash(h, task[len("/v1/tasks/"):], jesusTok, janTok)
	h.OK("/v1/network/access", M{"login": "jan", "repos": []string{repo}}, h.Frontend["jesus"])
	suggested := "/v1/suggestions/" + h.OK("/v1/suggestions", M{"repo": other, "kind": "task", "title": "t"}, h.Owner["jan"])["id"].(string)

	led := "?space=" + other
	edits := []M{{"file": "a.py", "regions": []string{"*"}}}
	chat := M{"app": "chat", "topic": "t", "with": []string{"jesus/a#led"}}
	requests := map[string]map[string]call{
		"GET /v1/events":                     {"owner": {"/v1/events" + led, nil}, "agent": {"/v1/events", nil}},
		"POST /v1/agents/register":           {"owner": {"/v1/agents/register", M{"agent": "jan/a#new", "owner": "jan", "space": other, "kind": "local_harness"}}},
		"POST /v1/agents/signal":             {"agent": {"/v1/agents/signal", M{"signal": "prompt"}}},
		"GET /v1/presence":                   {"owner": {"/v1/presence" + led, nil}, "agent": {"/v1/presence", nil}},
		"POST /v1/agents/{handle}/usage":     {"agent": {"/v1/agents/" + url.PathEscape("jan/a#led") + "/usage", M{"state": "ok", "source": "turn_ok"}}},
		"GET /v1/network":                    {"agent": {"/v1/network", nil}},
		"GET /v1/network/settings":           {"agent": {"/v1/network/settings", nil}},
		"POST /v1/threads/show":              {"owner": {"/v1/threads/show", M{"thread": thread}}, "agent": {"/v1/threads/show", M{"thread": thread}}},
		"POST /v1/threads/open":              {"owner": {"/v1/threads/open", chat}, "agent": {"/v1/threads/open", chat}},
		"POST /v1/send":                      {"agent": {"/v1/send", M{"id": "m-led", "from": "jan/a#led", "act": "say", "text": "t", "to": []M{{"kind": "agent", "id": "jesus/a#led"}}}}},
		"POST /v1/inbox":                     {"agent": {"/v1/inbox", M{"after_seq": 0}}},
		"POST /v1/receipts":                  {"agent": {"/v1/receipts", M{"message": "01LEDGERMSG", "state": "read"}}},
		"GET /v1/wakes/next":                 {"agent": {"/v1/wakes/next", nil}},
		"POST /v1/wakes/{id}/ack":            {"agent": {"/v1/wakes/" + wake + "/ack", M{}}},
		"POST /v1/wakes/{id}/claim":          {"agent": {"/v1/wakes/" + wake + "/claim", M{}}},
		"POST /v1/ask":                       {"agent": {"/v1/ask", M{"id": "q-led2", "to": "jesus/a#led", "question": secret}}},
		"GET /v1/asks/{id}":                  {"agent": {"/v1/asks/" + ask, nil}},
		"POST /v1/asks/{id}/answer":          {"agent": {"/v1/asks/" + ask + "/answer", M{"text": "t"}}},
		"POST /v1/asks/{id}/fail":            {"agent": {"/v1/asks/" + ask + "/fail", M{"reason": "r"}}},
		"POST /v1/webhook":                   {"owner": {"/v1/webhook", M{"agent": "jan/grok", "url": "https://example.com/w", "secret": strings.Repeat("s", 32)}}},
		"POST /v1/tasks":                     {"owner": {"/v1/tasks", M{"text": "t", "space": other}}, "agent": {"/v1/tasks", M{"text": "t"}}},
		"GET /v1/tasks/{id}":                 {"owner": {task, nil}, "agent": {task, nil}},
		"GET /v1/tasks/{id}/records":         {"owner": {task + "/records", nil}, "agent": {task + "/records", nil}},
		"POST /v1/tasks/{id}/claim":          {"agent": {task + "/claim", M{}}},
		"POST /v1/tasks/{id}/renew":          {"agent": {task + "/renew", M{"claim": "tc_x"}}},
		"POST /v1/tasks/{id}/snapshot":       {"agent": {task + "/snapshot", M{"claim": "tc_x"}}},
		"POST /v1/tasks/{id}/records":        {"agent": {task + "/records", M{"claim": "tc_x"}}},
		"POST /v1/tasks/{id}/resume":         {"agent": {task + "/resume", M{}}},
		"POST /v1/tasks/{id}/ask":            {"agent": {task + "/ask", M{"claim": "tc_x", "question": "q"}}},
		"POST /v1/tasks/{id}/answer":         {"owner": {task + "/answer", M{"text": "a"}}},
		"POST /v1/tasks/{id}/cancel":         {"owner": {task + "/cancel", M{"reason": "r"}}, "agent": {task + "/cancel", M{"reason": "r"}}},
		"POST /v1/suggestions":               {"agent": {"/v1/suggestions", M{"repo": other, "kind": "task", "title": "t"}}},
		"GET /v1/suggestions":                {"owner": {"/v1/suggestions" + "?repo=" + other, nil}, "agent": {"/v1/suggestions?mine=1", nil}},
		"POST /v1/suggestions/{id}/accept":   {"owner": {suggested + "/accept", M{}}},
		"POST /v1/suggestions/{id}/decline":  {"owner": {suggested + "/decline", M{"reason": "r"}}},
		"POST /v1/suggestions/{id}/withdraw": {"agent": {suggested + "/withdraw", M{}}},
		"POST /v1/intents/request":           {"agent": {"/v1/intents/request", M{"task": task[len("/v1/tasks/"):], "claim": "tc_x", "edits": edits}}},
		"POST /v1/intents/check":             {"agent": {"/v1/intents/check", M{"edits": edits}}},
		"POST /v1/intents/release": {"agent": {"/v1/intents/release", M{"task": task[len("/v1/tasks/"):], "claim": "tc_x",
			"commit": strings.Repeat("a", 40), "intents": []M{{"file": "a.py", "region": "*"}}}}},
		"GET /v1/intents": {"owner": {"/v1/intents?repo=" + other, nil}, "agent": {"/v1/intents", nil}},
		"POST /v1/decide": {"agent": {"/v1/decide", M{"id": "01LEDGERACT", "from": "jan/a#led", "act": "share_context", "text": "t",
			"thread": debated, "to": []M{{"kind": "thread", "id": debated}}}}},
		"POST /v1/owner":                   {"owner": {"/v1/owner", M{"decision": decision, "choice": "veto"}}},
		"GET /v1/coordinations":            {"owner": {"/v1/coordinations?repo=" + other, nil}, "agent": {"/v1/coordinations", nil}},
		"GET /v1/coordinations/{id}":       {"owner": {coordination, nil}, "agent": {coordination, nil}},
		"POST /v1/coordinations/{id}/act":  {"agent": {coordination + "/act", M{"act": "apart", "text": "t"}}},
		"POST /v1/decisions/{id}/override": {"owner": {"/v1/decisions/" + coordination[len("/v1/coordinations/"):] + "/override", M{"choice": "t"}}},
		"GET /v1/handoffs/next":            {"agent": {"/v1/handoffs/next", nil}},
		"POST /v1/handoffs/{id}/claim":     {"agent": {"/v1/handoffs/h_1/claim", M{}}},
		"POST /v1/handoffs/{id}/veto":      {"owner": {"/v1/handoffs/h_1/veto", M{}}},
		"POST /v1/handoffs/{id}/approve":   {"owner": {"/v1/handoffs/h_1/approve", M{}}},
		"POST /v1/tasks/{id}/hand-back":    {"owner": {task + "/hand-back", M{}}},
		"POST /mcp":                        {"agent": {"/mcp", M{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}},
		"GET /mcp":                         {"agent": {"/mcp", nil}},
	}
	var listed []string
	for k := range requests {
		listed = append(listed, k)
	}
	sort.Strings(listed)
	served := routeKeys(h.Hub, func(r *hub.Route) bool {
		return slices.Contains(r.Roles, "agent") || (slices.Contains(r.Roles, "owner") && !reflect.DeepEqual(r.Scope, hub.Network))
	})
	if !reflect.DeepEqual(listed, served) {
		t.Fatalf("every route an agent calls, or an owner calls about a repository, needs a row here:\n listed %v\n served %v", listed, served)
	}
	tokens := map[string]string{"owner": h.Owner["jan"], "agent": janTok}
	for key, calls := range requests {
		for role, c := range calls {
			status, raw := send(h, c, tokens[role])
			if status != 403 && status != 404 {
				t.Errorf("%s as %s: %d %s", key, role, status, raw)
			}
			if strings.Contains(string(raw), secret) {
				t.Errorf("%s as %s leaks: %s", key, role, raw)
			}
		}
	}
}

// tool calls a remote MCP tool and answers as a route would: 404 for not_found, 403 for any other refusal.
func tool(h *hubtest.Hub, token, name string, args M) (int, []byte) {
	_, raw := h.Call("POST", "/mcp", M{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": M{"name": name, "arguments": args}}, token)
	var answer struct {
		Result struct {
			Content []struct{ Text string }
			IsError bool
		}
	}
	json.Unmarshal(raw, &answer)
	text := []byte(answer.Result.Content[0].Text)
	var out M
	json.Unmarshal(text, &out)
	switch {
	case out["error"] == "not_found":
		return 404, text
	case answer.Result.IsError:
		return 403, text
	}
	return 200, text
}

// clash has two agents' tasks want the same region of a file and answers the coordination it opens.
func clash(h *hubtest.Hub, holding, holder, asker string) string {
	edits := []M{{"file": "a.py", "regions": []string{"*"}}}
	held := h.OK("/v1/tasks/"+holding+"/claim", M{}, holder)["claim"]
	h.OK("/v1/intents/request", M{"task": holding, "claim": held, "edits": edits}, holder)
	mine := h.OK("/v1/tasks", M{"text": "mine"}, asker)["id"].(string)
	claim := h.OK("/v1/tasks/"+mine+"/claim", M{}, asker)["claim"]
	return h.OK("/v1/intents/request", M{"task": mine, "claim": claim, "edits": edits}, asker)["coordination"].(string)
}

func TestAnOwnRouteActingOnAnotherRepositorysResourceAnswersAsForAnUnknownID(t *testing.T) {
	h := hubtest.Start(t, nil, Register)
	beta := map[string]string{}
	alpha := map[string]string{}
	for _, owner := range []string{"jesus", "jan"} {
		beta[owner] = h.Register(owner, owner+"/a#b", other, "")
		alpha[owner] = h.Register(owner, owner+"/a#a", repo, "")
		h.OK("/v1/agents/signal", M{"signal": "session_start"}, beta[owner])
		h.OK("/v1/agents/signal", M{"signal": "session_start"}, alpha[owner])
	}
	tb := h.OK("/v1/threads/open", M{"app": "chat", "topic": secret, "with": []string{"jan/a#b"}}, beta["jesus"])["thread"].(M)["id"].(string)
	said := M{"id": "01BETAMSG", "from": "jesus/a#b", "act": "say", "text": secret, "to": []M{{"kind": "owner", "id": "jan"}}}
	h.OK("/v1/send", said, beta["jesus"])
	h.OK("/v1/send", M{"id": "01BETAWAKE", "from": "jesus/a#b", "act": "say", "text": secret,
		"to": []M{{"kind": "agent", "id": "jan/a#b"}}}, beta["jesus"])
	wake := h.OK("/v1/wakes/next", nil, beta["jan"])["wake"].(string)
	betaTask := h.OK("/v1/tasks", M{"text": secret}, beta["jesus"])["id"].(string)
	betaDebate := h.OK("/v1/threads/open", M{"app": "discuss", "topic": secret, "with": []string{"jan/a#b"}}, beta["jesus"])["thread"].(M)["id"].(string)
	jan := alpha["jan"]
	fresh := func() M { return M{"id": platform.NewID(""), "from": "jan/a#a", "act": "say", "text": "t"} }
	with := func(m M, k string, v any) M { m[k] = v; return m }
	toThread := func(id string) []M { return []M{{"kind": "thread", "id": id}} }
	post := func(path string, body any) (int, []byte) { return h.Call("POST", path, body, jan) }
	named := map[string]struct {
		route string
		id    string
		call  func(id string) (int, []byte)
	}{
		"send to thread": {"POST /v1/send", tb, func(id string) (int, []byte) { return post("/v1/send", with(fresh(), "to", toThread(id))) }},
		"send reply": {"POST /v1/send", "01BETAMSG", func(id string) (int, []byte) {
			return post("/v1/send", with(with(fresh(), "in_reply_to", id), "to", []M{{"kind": "agent", "id": "jesus/a#a"}}))
		}},
		"inbox thread":    {"POST /v1/inbox", tb, func(id string) (int, []byte) { return post("/v1/inbox", M{"thread": id}) }},
		"receipt message": {"POST /v1/receipts", "01BETAMSG", func(id string) (int, []byte) { return post("/v1/receipts", M{"message": id, "state": "read"}) }},
		"show thread":     {"POST /v1/threads/show", tb, func(id string) (int, []byte) { return post("/v1/threads/show", M{"thread": id}) }},
		"decide in thread": {"POST /v1/decide", betaDebate, func(id string) (int, []byte) {
			return post("/v1/decide", with(with(with(fresh(), "act", "share_context"), "thread", id), "to", toThread(id)))
		}},
		"ack wake":   {"POST /v1/wakes/{id}/ack", wake, func(id string) (int, []byte) { return post("/v1/wakes/"+id+"/ack", M{}) }},
		"claim wake": {"POST /v1/wakes/{id}/claim", wake, func(id string) (int, []byte) { return post("/v1/wakes/"+id+"/claim", M{}) }},
		"claim handoff": {"POST /v1/handoffs/{id}/claim", "h_BETA", func(id string) (int, []byte) {
			return post("/v1/handoffs/"+id+"/claim", M{})
		}},
		"mcp inbox": {"POST /mcp", tb, func(id string) (int, []byte) { return tool(h, jan, "pastor_inbox", M{"thread": id}) }},
		"mcp task":  {"POST /mcp", betaTask, func(id string) (int, []byte) { return tool(h, jan, "pastor_task", M{"action": "show", "task": id}) }},
	}
	h.Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`INSERT INTO handoffs(id, task, space, pause, paused_by, owner, agent, taker, state, give, why,
			record_seq, opens_ms, deadline_ms, created_ms, updated_ms) VALUES ('h_BETA', ?, ?, 1, 'jesus/a#b', 'jesus', 'jan/a#b',
			'jan', 'open', 'auto', 'stopped', 0, 0, 9000000000000000, 0, 0)`, betaTask, other)
		return err
	})
	covered := map[string]bool{"POST /v1/agents/signal": true, "GET /v1/wakes/next": true, "POST /v1/agents/{handle}/usage": true,
		"POST /v1/intents/check": true, "GET /v1/handoffs/next": true, "GET /mcp": true}
	for _, n := range named {
		covered[n.route] = true
	}
	for _, key := range routeKeys(h.Hub, func(r *hub.Route) bool { return reflect.DeepEqual(r.Scope, hub.Own) }) {
		if !covered[key] {
			t.Errorf("%s acts in the caller's own repository; name a resource of another one here", key)
		}
	}
	const unknown = "t_UNKNOWN0000"
	for name, n := range named {
		status, raw := n.call(n.id)
		unknownStatus, unknownRaw := n.call(unknown)
		if status != 403 && status != 404 {
			t.Errorf("%s: %d %s", name, status, raw)
		}
		if status != unknownStatus || strings.ReplaceAll(string(raw), n.id, "ID") != strings.ReplaceAll(string(unknownRaw), unknown, "ID") {
			t.Errorf("%s answers differently for another repository's id:\n %d %s\n %d %s", name, status, raw, unknownStatus, unknownRaw)
		}
	}
	// A check names tasks only to leave their regions out; another repository's task is ignored as an unknown one.
	checked := func(id string) (int, []byte) {
		return post("/v1/intents/check", M{"edits": []M{{"file": "a.py", "regions": []string{"*"}}},
			"tasks": []M{{"task": id, "claim": "tc_x"}}, "former": []string{id}})
	}
	status, raw := checked(betaTask)
	unknownStatus, unknownRaw := checked(unknown)
	if status != unknownStatus || string(raw) != string(unknownRaw) {
		t.Errorf("intents check answers differently for another repository's task:\n %d %s\n %d %s", status, raw, unknownStatus, unknownRaw)
	}
	replayed := map[string]func() (int, []byte){
		"message": func() (int, []byte) {
			return post("/v1/send", M{"id": "01BETAMSG", "from": "jan/a#a", "act": "say", "text": "t",
				"to": []M{{"kind": "agent", "id": "jesus/a#a"}}})
		},
		"register": func() (int, []byte) {
			return h.Call("POST", "/v1/agents/register", M{"agent": "jan/a#b", "owner": "jan", "space": repo, "kind": "local_harness"}, h.Owner["jan"])
		},
	}
	answers := map[string][]byte{}
	for name, f := range replayed {
		status, raw := f()
		if status != 409 {
			t.Errorf("replayed %s: %d %s", name, status, raw)
		}
		answers[name] = raw
	}
	_, answers["inbox"] = post("/v1/inbox", M{"after_seq": 0})
	for name, raw := range answers {
		if strings.Contains(string(raw), secret) || strings.Contains(string(raw), "jesus/a#b") {
			t.Errorf("%s leaks: %s", name, raw)
		}
	}
	var box M
	json.Unmarshal(answers["inbox"], &box)
	if !reflect.DeepEqual(box, M{"messages": []any{}}) {
		t.Errorf("jan's agent in %s sees mail of %s: %v", repo, other, box)
	}
}
