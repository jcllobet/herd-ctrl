package mcp_test

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/webhooks"
)

// Port of test_flow_hosted's stand-in flow, which waited for /mcp: a hosted agent woken by a signed webhook
// with ids only reads its mail and votes through the remote MCP tools.

const (
	label      = "[stand-in]"
	standInFor = "Jesús's Grok Bot (stand-in)"
	hostedRepo = "github.com/jcllobet/pastor-ai"
	whSecret   = "whsec-flow-0123456789"
	flowStart  = 1_800_000_000_000
)

var proposals = map[string]bool{"propose": true, "counter": true, "amend": true}

func decisionAct(act string) bool {
	switch act {
	case "share_context", "accept", "withdraw", "escalate", "change_mode", "argue", "concede", "suggest", "adopt", "reject", "decide":
		return true
	}
	return proposals[act]
}

// standIn is a labeled stand-in for a hosted agent: it verifies each wake, then reads its inbox over /mcp,
// shares context in every decision it hears of and accepts proposals from others.
type standIn struct {
	h        *hubtest.Hub
	client   *client
	mu       sync.Mutex
	wakes    []string
	calls    []string
	lines    []string
	shared   map[string]bool
	toAccept map[string]M
	order    []string
	runs     sync.WaitGroup
	running  sync.Mutex
	server   *httptest.Server
}

func newStandIn(h *hubtest.Hub, token string) *standIn {
	s := &standIn{h: h, client: &client{h: h, token: token}, shared: map[string]bool{}, toAccept: map[string]M{}}
	s.server = httptest.NewServer(http.HandlerFunc(s.onWake))
	h.T.Cleanup(func() { s.runs.Wait(); s.server.Close() })
	return s
}

func (s *standIn) report(text string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.lines = append(s.lines, label+" "+text)
}

func (s *standIn) onWake(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	if err := webhooks.Verify(whSecret, r.Header.Get("X-Pastor-Timestamp"), r.Header.Get("X-Pastor-Signature"), body, platform.NowMS()); err != nil {
		w.WriteHeader(401)
		return
	}
	var wake struct {
		Threads  []string `json:"threads"`
		Messages []string `json:"messages"`
	}
	json.Unmarshal(body, &wake)
	if len(wake.Threads) == 0 && len(wake.Messages) == 0 {
		s.report("answered the hub's signed test ping")
		w.Write([]byte(`{"ok": true}`))
		return
	}
	s.mu.Lock()
	s.wakes = append(s.wakes, string(body))
	s.mu.Unlock()
	s.runs.Add(1)
	go s.run()
	w.WriteHeader(202)
	w.Write([]byte(`{"ok": true}`))
}

// rpc posts one message to /mcp as the hosted agent; it runs off the test goroutine, so it never fails the test.
func (s *standIn) rpc(method string, params M, notify bool) M {
	msg := M{"jsonrpc": "2.0", "method": method}
	if params != nil {
		msg["params"] = params
	}
	if !notify {
		s.client.nextID++
		msg["id"] = s.client.nextID
	}
	name, _ := params["name"].(string)
	s.mu.Lock()
	s.calls = append(s.calls, method+":"+name)
	s.mu.Unlock()
	raw, _ := json.Marshal(msg)
	req, _ := http.NewRequest("POST", s.h.URL+"/mcp", bytes.NewReader(raw))
	req.Header.Set("Authorization", "Bearer "+s.client.token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("MCP-Protocol-Version", "2025-06-18")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil
	}
	defer resp.Body.Close()
	var answer M
	json.NewDecoder(resp.Body).Decode(&answer)
	return answer
}

func (s *standIn) tool(name string, args M) (M, bool) {
	answer := s.rpc("tools/call", M{"name": name, "arguments": args}, false)
	result, _ := answer["result"].(M)
	if result == nil {
		return nil, true
	}
	var out M
	json.Unmarshal([]byte(result["content"].([]any)[0].(M)["text"].(string)), &out)
	return out, result["isError"].(bool)
}

func (s *standIn) run() {
	defer s.runs.Done()
	s.running.Lock()
	defer s.running.Unlock()
	s.rpc("initialize", M{"protocolVersion": "2025-06-18", "capabilities": M{}, "clientInfo": M{"name": "pastor-hosted-standin", "version": "1"}}, false)
	s.rpc("notifications/initialized", nil, true)
	s.rpc("tools/list", nil, false)
	s.report("connected to /mcp")
	for loop := 0; loop < 5; loop++ {
		entries, failed := s.tool("pastor_inbox", M{})
		if failed || len(entries["messages"].([]any)) == 0 {
			s.report("inbox empty, run over")
			return
		}
		for _, e := range entries["messages"].([]any) {
			s.handle(e.(M))
		}
		for _, thread := range s.order {
			if _, ok := s.toAccept[thread]; ok {
				s.accept(thread)
			}
		}
	}
}

func (s *standIn) handle(entry M) {
	id, act, thread, sender := entry["id"].(string), entry["act"].(string), entry["thread"].(string), entry["from"].(string)
	switch {
	case sender == "hub":
		s.report("read a hub notice " + id)
	case act == "ask":
		s.tool("pastor_send", M{"to": sender, "in_reply_to": id, "act": "answer",
			"text": label + " " + standInFor + " read your question " + id + " and has no further context to add."})
		s.report("answered ask " + id)
	case decisionAct(act):
		s.share(thread)
		if proposals[act] && sender != grok {
			if _, ok := s.toAccept[thread]; !ok {
				s.order = append(s.order, thread)
			}
			s.toAccept[thread] = entry
		}
	default:
		s.report("read " + act + " " + id)
	}
}

func (s *standIn) share(thread string) {
	if s.shared[thread] {
		return
	}
	answer, failed := s.tool("pastor_decide", M{"thread": thread, "act": "share_context",
		"text": label + " Context from " + standInFor + ": a hosted agent with no laptop, reached by webhook."})
	message, _ := answer["message"].(string)
	if !failed || strings.Contains(message, "already shared") || strings.Contains(message, "context exchange is over") {
		s.shared[thread] = true
	}
	s.report("shared context in " + thread)
}

func (s *standIn) accept(thread string) {
	proposal := s.toAccept[thread]
	answer, failed := s.tool("pastor_decide", M{"thread": thread, "act": "accept",
		"text": label + " " + standInFor + " accepts the plan " + proposal["id"].(string) + " as proposed."})
	if message, _ := answer["message"].(string); failed && strings.Contains(message, "not resolving") {
		return
	}
	delete(s.toAccept, thread)
	s.report("accepted " + proposal["id"].(string))
}

func TestTheStandInIsWokenWithIDsOnlyReadsThroughMCPAndVotes(t *testing.T) {
	h := hubtest.NewCase(t, flowStart, nil, components.Register)
	grokToken := h.JoinCard(M{"agent": grok, "space": hostedRepo, "kind": "hosted_agent", "harness": nil, "name": standInFor,
		"reach":         M{"inbound": []string{"webhook"}, "outbound": []string{"mcp_remote", "http"}, "interrupt": "none", "typical_reply_s": 60},
		"accepts_modes": []string{"peers", "debate", "first_come"}}, false)
	janToken := h.Join(jan, hostedRepo, "", true)
	jesusToken := h.Join(jesus, hostedRepo, "", true)
	s := newStandIn(h.Hub, grokToken)
	hubtest.Eq(t, h.OK("/v1/webhook", M{"agent": grok, "url": s.server.URL + "/wake", "secret": whSecret}, h.Owner["jesus"]), M{"ok": true})
	tick := func() { h.Tick(0); s.runs.Wait() }
	decide := func(token, sender, thread, act string, data M) {
		e := M{"id": platform.NewID(""), "from": sender, "to": []M{{"kind": "thread", "id": thread}}, "thread": thread,
			"act": act, "text": act + " from " + sender + " FLOW-TEXT-" + act}
		if data != nil {
			e["data"] = []M{data}
		}
		h.OK("/v1/decide", e, token)
	}
	thread := h.OK("/v1/threads/open", M{"app": "discuss", "topic": "refunds CSV export", "with": []string{grok, jan}}, jesusToken)["thread"].(M)["id"].(string)
	decide(jesusToken, jesus, thread, "share_context", nil)
	tick()
	decide(janToken, jan, thread, "share_context", nil)
	decide(janToken, jan, thread, "propose", M{"schema": "plan@1", "value": M{"steps": []M{{"step": 1, "agent": jan, "does": "write the export"}}}})
	h.Clock.Advance(webhooks.DebounceMS)
	tick()
	decide(jesusToken, jesus, thread, "accept", nil)

	var joined []any
	for _, e := range h.Events("agent.joined") {
		if e.Data["kind"] == "hosted_agent" {
			joined = append(joined, []any{e.Data["agent"], e.Data["name"]})
		}
	}
	hubtest.Eq(t, joined, []any{[]any{grok, standInFor}})
	hubtest.Eq(t, len(h.Events("wake.sent")), 2)
	var grokActs []any
	acts := h.Events("decision.act")
	for _, e := range acts {
		if e.Actor == grok {
			grokActs = append(grokActs, e.Data["act"])
		}
	}
	hubtest.Eq(t, grokActs, []any{"share_context", "accept"})
	hubtest.Eq(t, acts[len(acts)-1].Data["phase"], "agreed")
	hubtest.Eq(t, len(s.wakes), 2)
	for _, body := range s.wakes {
		var wake M
		json.Unmarshal([]byte(body), &wake)
		var keys []string
		for k := range wake {
			keys = append(keys, k)
		}
		if len(keys) != 6 || wake["event"] == nil || wake["instructions"] == nil || strings.Contains(body, "FLOW-TEXT") {
			t.Fatalf("a wake carries more than ids: %s", body)
		}
	}
	hubtest.Eq(t, s.calls[:5], []string{"initialize:", "notifications/initialized:", "tools/list:", "tools/call:pastor_inbox",
		"tools/call:pastor_decide"})
	var presence []any
	for _, e := range h.Events("agent.presence") {
		if e.Data["agent"] == grok {
			presence = append(presence, e.Data["presence"])
		}
	}
	hubtest.Eq(t, presence, []any{"asleep", "busy_interruptible", "asleep", "busy_interruptible", "asleep"})
	for _, line := range s.lines {
		if !strings.HasPrefix(line, label+" ") {
			t.Fatal(line)
		}
	}
	var labeled []bool
	for _, e := range h.Events("message.sent") {
		if e.Data["from"] == grok {
			labeled = append(labeled, strings.HasPrefix(e.Data["text"].(string), label))
		}
	}
	hubtest.Eq(t, labeled, []bool{true, true})
}
