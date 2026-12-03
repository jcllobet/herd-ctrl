package localmcp

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"reflect"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// Ports of test_local_mcp.py. The server runs as a child process, as a harness starts it, so the daemon can
// trace it to the session whose hooks share its parent.

func TestMain(m *testing.M) {
	if os.Getenv("LOCALMCP_SERVE") == "1" {
		if err := New(Options{Daemon: os.Getenv("LOCALMCP_DAEMON")}).Serve(os.Stdin, os.Stdout); err != nil {
			os.Exit(1)
		}
		os.Exit(0)
	}
	os.Exit(m.Run())
}

func mcp(t *testing.T, requests []M, cwd, daemonURL string, env ...string) (map[string]M, int) {
	t.Helper()
	var in bytes.Buffer
	for _, r := range requests {
		raw, _ := json.Marshal(r)
		in.Write(append(raw, '\n'))
	}
	cmd := exec.Command(os.Args[0], "-test.run=^$")
	cmd.Dir = cwd
	cmd.Stdin = &in
	cmd.Env = append([]string{"PATH=" + os.Getenv("PATH"), "PASTOR_HOME=" + cwd, "LOCALMCP_SERVE=1",
		"LOCALMCP_DAEMON=" + daemonURL, "PASTOR_LOG=off"}, env...)
	out, err := cmd.Output()
	code := 0
	if exit, ok := err.(*exec.ExitError); ok {
		code = exit.ExitCode()
	} else if err != nil {
		t.Fatal(err)
	}
	replies := map[string]M{}
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		if line == "" {
			continue
		}
		var r M
		if err := json.Unmarshal([]byte(line), &r); err != nil {
			t.Fatalf("not JSON: %q", line)
		}
		replies[fmt.Sprint(r["id"])] = r
	}
	return replies, code
}

func call(n int, name string, arguments M) M {
	return M{"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": M{"name": name, "arguments": arguments}}
}

func result(t *testing.T, reply M) (M, bool) {
	t.Helper()
	r, _ := reply["result"].(M)
	content, _ := r["content"].([]any)
	if len(content) != 1 {
		t.Fatalf("no content in %v", reply)
	}
	var payload M
	json.Unmarshal([]byte(content[0].(M)["text"].(string)), &payload)
	return payload, r["isError"] == true
}

func nowhere(t *testing.T) string {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	return "http://" + ln.Addr().String()
}

func TestToolsAreListedFromTheContractSchemasTheRemoteServerListsToo(t *testing.T) {
	replies, _ := mcp(t, []M{{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}, t.TempDir(), nowhere(t))
	listed := map[string]M{}
	for _, item := range replies["1"]["result"].(M)["tools"].([]any) {
		tool := item.(M)
		listed[tool["name"].(string)] = tool
	}
	var names []string
	for name := range listed {
		names = append(names, name)
	}
	sort.Strings(names)
	want := []string{"pastor_ask", "pastor_decide", "pastor_discuss", "pastor_inbox", "pastor_send", "pastor_status", "pastor_task"}
	if !reflect.DeepEqual(names, want) {
		t.Fatalf("tools %v", names)
	}
	for _, name := range want {
		schema := contract.Schemas()["tool."+name+"@1"]
		raw, _ := json.Marshal(schema)
		var expected M
		json.Unmarshal(raw, &expected)
		if listed[name]["description"] != expected["description"] {
			t.Errorf("%s description %q", name, listed[name]["description"])
		}
		for _, k := range []string{"$schema", "$id", "description"} {
			delete(expected, k)
		}
		if !reflect.DeepEqual(listed[name]["inputSchema"], expected) {
			t.Errorf("%s inputSchema %v", name, listed[name]["inputSchema"])
		}
	}
}

func TestInitializeEchoesAKnownProtocolAndNotificationsGetNoReply(t *testing.T) {
	replies, _ := mcp(t, []M{
		{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": M{"protocolVersion": "2025-06-18",
			"capabilities": M{}, "clientInfo": M{"name": "t", "version": "0"}}},
		{"jsonrpc": "2.0", "method": "notifications/initialized"},
		{"jsonrpc": "2.0", "id": 2, "method": "ping"},
		{"jsonrpc": "2.0", "id": 3, "method": "resources/list"}}, t.TempDir(), nowhere(t))
	if len(replies) != 3 {
		t.Fatalf("replies %v", replies)
	}
	info := replies["1"]["result"].(M)
	if info["protocolVersion"] != "2025-06-18" || info["serverInfo"].(M)["name"] != "pastor" {
		t.Fatalf("initialize %v", info)
	}
	if _, ok := info["capabilities"].(M)["tools"]; !ok || !strings.Contains(info["instructions"].(string), "not your owner") {
		t.Fatalf("initialize %v", info)
	}
	if !reflect.DeepEqual(replies["2"]["result"], M{}) || replies["3"]["error"].(M)["code"] != -32601.0 {
		t.Fatalf("ping %v, unknown %v", replies["2"], replies["3"])
	}
}

func TestAnUnknownProtocolGetsTheNewestAndALineThatIsNotJSONAParseError(t *testing.T) {
	replies, _ := mcp(t, []M{{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": M{"protocolVersion": "1999-01-01"}}},
		t.TempDir(), nowhere(t))
	if replies["1"]["result"].(M)["protocolVersion"] != Protocols[0] {
		t.Fatalf("initialize %v", replies["1"])
	}
	var out bytes.Buffer
	(&Server{Daemon: nowhere(t)}).Serve(strings.NewReader("{not json\n[1]\n"), &out)
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 2 || !strings.Contains(lines[0], "-32700") || !strings.Contains(lines[1], "-32600") {
		t.Fatalf("answers %q", lines)
	}
}

func TestWithTheDaemonDownAToolSaysOfflineAndTheServerKeepsServing(t *testing.T) {
	replies, code := mcp(t, []M{call(1, "pastor_send", M{"to": "jan", "text": "hello"}), call(2, "pastor_status", M{})},
		t.TempDir(), nowhere(t))
	for _, n := range []string{"1", "2"} {
		payload, isError := result(t, replies[n])
		if !isError || payload["offline"] != true || !strings.Contains(payload["hint"].(string), "pastor daemon") {
			t.Fatalf("%s: %v", n, payload)
		}
	}
	if code != 0 {
		t.Fatalf("exit %d", code)
	}
}

func TestArgumentsThatBreakTheToolSchemaAreRejectedWithTheField(t *testing.T) {
	replies, _ := mcp(t, []M{call(1, "pastor_send", M{"text": "no recipient"}), call(2, "pastor_nope", M{})}, t.TempDir(), nowhere(t))
	payload, isError := result(t, replies["1"])
	if !isError || payload["error"] != "invalid_input" || !strings.Contains(payload["message"].(string), "$.to") {
		t.Fatalf("send %v", payload)
	}
	if _, isError := result(t, replies["2"]); !isError {
		t.Fatal("an unknown tool was not an error")
	}
}

type withDaemon struct {
	t   *testing.T
	hub *laptoptest.Hub
	l   *laptoptest.Laptop
	cwd string
}

func newWithDaemon(t *testing.T) *withDaemon {
	hub := laptoptest.Start(t)
	cwd := t.TempDir()
	hub.Token("jesus", "jesus/codex#01a1", "demo")
	return &withDaemon{t: t, hub: hub, l: hub.Laptop("jan", cwd, daemon.Options{LingerS: 30, Space: "demo"}), cwd: cwd}
}

func (w *withDaemon) session(sid string, ppid int) string {
	w.t.Helper()
	query := []string{}
	if ppid != 0 {
		query = []string{"ppid", strconv.Itoa(ppid)}
	}
	w.l.Hook("/hook/session", M{"session_id": sid, "cwd": w.cwd, "hook_event_name": "SessionStart"}, "claude-code", query...)
	agent := w.l.Agent("claude-code", sid)
	laptoptest.Eventually(w.t, 10*time.Second, func() bool { return w.hub.Live(agent) })
	return agent
}

func (w *withDaemon) sent() []laptoptest.Call { return w.hub.Called("/v1/send") }

func TestPastorSendGoesOutAsTheSessionInTheSameFolder(t *testing.T) {
	w := newWithDaemon(t)
	agent := w.session("only", 0)
	replies, _ := mcp(t, []M{call(1, "pastor_send", M{"to": "jesus", "text": "hi from Jan's agent", "act": "ask"})}, w.cwd, w.l.URL)
	payload, isError := result(t, replies["1"])
	if isError {
		t.Fatalf("send %v", payload)
	}
	sent := w.sent()[0]
	if sent.Agent != agent || sent.Body["from"] != agent {
		t.Fatalf("sent as %s from %v", sent.Agent, sent.Body["from"])
	}
	if !reflect.DeepEqual(sent.Body["to"], []any{M{"kind": "owner", "id": "jesus"}}) {
		t.Fatalf("to %v", sent.Body["to"])
	}
	if payload["message"].(M)["id"] != sent.Body["id"] {
		t.Fatalf("answer %v", payload)
	}
}

func TestTheSessionWhoseHooksShareTheServersParentWinsOverAMoreRecentOne(t *testing.T) {
	w := newWithDaemon(t)
	mine := w.session("mine", os.Getpid())
	w.session("newer", 0)
	replies, _ := mcp(t, []M{call(1, "pastor_send", M{"to": "jesus", "text": "which one am I?"})}, w.cwd, w.l.URL)
	if payload, isError := result(t, replies["1"]); isError {
		t.Fatalf("send %v", payload)
	}
	if from := w.sent()[0].Body["from"]; from != mine {
		t.Fatalf("sent from %v, not %s", from, mine)
	}
}

func TestPastorStatusNamesTheSessionAndItsUnreadMessages(t *testing.T) {
	w := newWithDaemon(t)
	agent := w.session("st", 0)
	sent := w.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, "unread question", nil)
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		replies, _ := mcp(t, []M{call(1, "pastor_status", M{})}, w.cwd, w.l.URL)
		payload, _ := result(t, replies["1"])
		unread, _ := payload["unread"].([]any)
		return len(unread) == 1
	})
	replies, _ := mcp(t, []M{call(1, "pastor_status", M{})}, w.cwd, w.l.URL)
	payload, isError := result(t, replies["1"])
	if isError || payload["agent"] != agent || payload["presence"] != "idle" {
		t.Fatalf("status %v", payload)
	}
	if unread := payload["unread"].([]any); unread[0].(M)["id"] != sent["id"] {
		t.Fatalf("unread %v", unread)
	}
}

func TestAReplyMarksTheOriginalReadAndCarriesInReplyTo(t *testing.T) {
	w := newWithDaemon(t)
	agent := w.session("re", 0)
	sent := w.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, "question", nil)
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		replies, _ := mcp(t, []M{call(1, "pastor_status", M{})}, w.cwd, w.l.URL)
		payload, _ := result(t, replies["1"])
		unread, _ := payload["unread"].([]any)
		return len(unread) == 1
	})
	replies, _ := mcp(t, []M{call(1, "pastor_send", M{"to": "jesus/codex#01a1", "text": "answer", "in_reply_to": sent["id"]})}, w.cwd, w.l.URL)
	if payload, isError := result(t, replies["1"]); isError {
		t.Fatalf("send %v", payload)
	}
	body := w.sent()[0].Body
	if body["in_reply_to"] != sent["id"] || body["act"] != "answer" {
		t.Fatalf("reply %v", body)
	}
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		read := w.hub.Receipts("read")
		return len(read) == 1 && read[0]["message"] == sent["id"]
	})
	replies, _ = mcp(t, []M{call(1, "pastor_status", M{})}, w.cwd, w.l.URL)
	if payload, _ := result(t, replies["1"]); len(payload["unread"].([]any)) != 0 {
		t.Fatalf("still unread %v", payload["unread"])
	}
}

func TestADecisionActCarriesItsProposalAsTypedData(t *testing.T) {
	w := newWithDaemon(t)
	w.session("dec", 0)
	plan := M{"steps": []any{M{"step": 1, "agent": "jan/claude-code#9a1", "does": "switch callers"}}}
	mcp(t, []M{call(1, "pastor_decide", M{"thread": "t_9", "act": "propose", "text": "my plan", "proposal": plan})}, w.cwd, w.l.URL)
	called := w.hub.Called("/v1/decide")
	if len(called) != 1 {
		t.Fatalf("decide calls %v", called)
	}
	body := called[0].Body
	raw, _ := json.Marshal([]any{M{"schema": "plan@1", "value": plan}})
	var want any
	json.Unmarshal(raw, &want)
	if body["thread"] != "t_9" || !reflect.DeepEqual(body["to"], []any{M{"kind": "thread", "id": "t_9"}}) || !reflect.DeepEqual(body["data"], want) {
		t.Fatalf("decide %v", body)
	}
}

func TestPastorInboxReadsFromTheHubAndMarksWhatItReturnedRead(t *testing.T) {
	w := newWithDaemon(t)
	agent := w.session("in", 0)
	sent := w.hub.Send("jesus/codex#01a1", []any{M{"kind": "agent", "id": agent}}, "in the inbox", nil)
	replies, _ := mcp(t, []M{call(1, "pastor_inbox", M{})}, w.cwd, w.l.URL)
	payload, isError := result(t, replies["1"])
	messages, _ := payload["messages"].([]any)
	if isError || len(messages) != 1 {
		t.Fatalf("inbox %v", payload)
	}
	if id := messages[0].(M)["id"]; id != sent["id"] {
		t.Fatalf("inbox %v", messages)
	}
	laptoptest.Eventually(t, 10*time.Second, func() bool {
		read := w.hub.Receipts("read")
		return len(read) == 1 && read[0]["message"] == sent["id"]
	})
}

func TestWithNoSessionInThisFolderTheCallSaysSo(t *testing.T) {
	w := newWithDaemon(t)
	replies, _ := mcp(t, []M{call(1, "pastor_status", M{})}, w.cwd, w.l.URL)
	payload, isError := result(t, replies["1"])
	if !isError || payload["error"] != "not_found" {
		t.Fatalf("status %v", payload)
	}
}
