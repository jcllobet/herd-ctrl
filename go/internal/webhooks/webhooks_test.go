package webhooks

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
)

type M = hubtest.M

const (
	start  = 1_800_000_000_000
	grok   = "jesus/grok"
	jan    = "jan/claude-code#1"
	secret = "whsec-0123456789abcdef"
)

var body = []byte(`{"event":"pastor.wake"}`)

func code(err error) string {
	if pe, ok := err.(*platform.Error); ok {
		return pe.Code
	}
	return ""
}

func TestTheSignatureIsTheContractsHMACSHA256OfMSDotBody(t *testing.T) {
	want := "sha256=c14b0d911b2c64377942c2260ca0b5e83626310b168e2831f82d0955956b39bc"
	if got := Sign(secret, start, body); got != want {
		t.Fatal(got)
	}
}

func TestASignedWakeWithinTheWindowIsAccepted(t *testing.T) {
	stamp := int64(start - ReplayWindowMS)
	if err := Verify(secret, strconv.FormatInt(stamp, 10), Sign(secret, stamp, body), body, start); err != nil {
		t.Fatal(err)
	}
}

func TestABadSignatureIsRejected(t *testing.T) {
	good := Sign(secret, start, body)
	for _, tc := range []struct {
		secret, signature string
		body              []byte
	}{{secret, good, append(append([]byte{}, body...), ' ')}, {"another-secret-0000", good, body},
		{secret, "sha256=" + strings.Repeat("0", 64), body}, {secret, "", body}} {
		if err := Verify(tc.secret, strconv.FormatInt(start, 10), tc.signature, tc.body, start); code(err) != "unauthorized" {
			t.Fatal(err)
		}
	}
}

func TestAReplayedWakeOlderThan5MinutesIsRejected(t *testing.T) {
	for _, stamp := range []int64{start - ReplayWindowMS - 1, start - 6*60*1000, start + 6*60*1000} {
		err := Verify(secret, strconv.FormatInt(stamp, 10), Sign(secret, stamp, body), body, start)
		if err == nil || !strings.Contains(err.Error(), "5 minutes") {
			t.Fatal(stamp, err)
		}
	}
}

func TestATimestampThatIsNotMillisecondsIsRejected(t *testing.T) {
	if err := Verify(secret, "yesterday", Sign(secret, start, body), body, start); err == nil {
		t.Fatal("accepted")
	}
}

type request struct {
	header http.Header
	body   []byte
	path   string
}

// receiver is a hosted agent's webhook that answers each POST with the next queued status (200 when none).
type receiver struct {
	mu       sync.Mutex
	requests []request
	statuses []int
	server   *httptest.Server
	url      string
	onWake   func(Wake, http.Header, []byte)
}

func newReceiver(t *testing.T) *receiver {
	r := &receiver{}
	r.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		raw, _ := io.ReadAll(req.Body)
		r.mu.Lock()
		r.requests = append(r.requests, request{req.Header.Clone(), raw, req.URL.RequestURI()})
		status := 200
		if len(r.statuses) > 0 {
			status, r.statuses = r.statuses[0], r.statuses[1:]
		}
		on := r.onWake
		r.mu.Unlock()
		if status == 302 {
			w.Header().Set("Location", r.url)
		}
		w.WriteHeader(status)
		if on != nil && status == 200 {
			var wake Wake
			json.Unmarshal(raw, &wake)
			on(wake, req.Header, raw)
		}
	}))
	r.url = r.server.URL + "/hook?team=demo"
	t.Cleanup(r.server.Close)
	return r
}

func (r *receiver) wakes() []Wake {
	r.mu.Lock()
	defer r.mu.Unlock()
	var out []Wake
	for _, q := range r.requests {
		var w Wake
		json.Unmarshal(q.body, &w)
		out = append(out, w)
	}
	return out
}

func (r *receiver) count() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.requests)
}

type wakesCase struct {
	*hubtest.Case
	recv *receiver
}

func newWakes(t *testing.T) *wakesCase {
	c := &wakesCase{hubtest.NewCase(t, start, nil, registry.Register, network.Register, delivery.Register, Register), newReceiver(t)}
	c.Join(grok, "", "hosted_agent", false)
	c.Join(jan, "", "", true)
	return c
}

func (c *wakesCase) register(url, agent, token string) (int, M) {
	if url == "" {
		url = c.recv.url
	}
	if agent == "" {
		agent = grok
	}
	if token == "" {
		token = c.Owner["jesus"]
	}
	return c.Post("/v1/webhook", M{"agent": agent, "url": url, "secret": secret}, token)
}

func (c *wakesCase) send(text, act, thread string) M {
	extra := M{"act": act}
	if thread != "" {
		extra["thread"] = thread
	}
	return c.Send(jan, []M{{"kind": "agent", "id": grok}}, text, extra)["message"].(M)
}

func (c *wakesCase) presence() []any {
	var out []any
	for _, e := range c.Events("agent.presence") {
		if e.Data["agent"] == grok {
			out = append(out, e.Data["presence"])
		}
	}
	return out
}

func (c *wakesCase) attempts(kind string) []any {
	var out []any
	for _, e := range c.Events(kind) {
		out = append(out, e.Data["attempt"])
	}
	return out
}

func messagesOf(ws []Wake) [][]string {
	var out [][]string
	for _, w := range ws {
		out = append(out, w.Messages)
	}
	return out
}

func TestAWebhookIsRegisteredOnlyAfterASignedTestPingAnswers(t *testing.T) {
	c := newWakes(t)
	status, out := c.register("", "", "")
	hubtest.Eq(t, []any{status, out}, []any{200, M{"ok": true}})
	hubtest.Eq(t, c.recv.count(), 1)
	ping := c.recv.requests[0]
	if err := Verify(secret, ping.header.Get("X-Pastor-Timestamp"), ping.header.Get("X-Pastor-Signature"), ping.body, platform.NowMS()); err != nil {
		t.Fatal(err)
	}
	if err := contract.Parse("wake@1", ping.body, nil); err != nil {
		t.Fatal(err)
	}
	w := c.recv.wakes()[0]
	hubtest.Eq(t, []any{w.Agent, w.Threads, w.Messages}, []any{grok, []string{}, []string{}})
	hubtest.Eq(t, ping.path, "/hook?team=demo")
	hubtest.Eq(t, c.presence(), []any{"asleep"})
	logged, _ := json.Marshal(c.Events())
	if bytes.Contains(logged, []byte(secret)) || bytes.Contains(logged, []byte(c.recv.url)) {
		t.Fatal("the event log holds the webhook's secret or URL")
	}
}

func TestAPingThatFailsOrRedirectsRegistersNothing(t *testing.T) {
	c := newWakes(t)
	c.recv.statuses = []int{500, 302}
	for i := 0; i < 2; i++ {
		if status, out := c.register("", "", ""); status != 400 || out["error"] != "invalid_input" {
			t.Fatal(status, out)
		}
	}
	hubtest.Eq(t, c.recv.count(), 2)
	hubtest.Eq(t, c.presence(), []any(nil))
	c.send("no webhook, so no wake", "say", "")
	c.Tick(0)
	hubtest.Eq(t, c.recv.count(), 2)
}

func TestOnlyTheOwnerRegistersAndOnlyForAHostedAgent(t *testing.T) {
	c := newWakes(t)
	if _, out := c.register("", "", c.Owner["jan"]); out["error"] != "forbidden" {
		t.Fatal(out)
	}
	if _, out := c.register("", jan, c.Owner["jan"]); out["error"] != "invalid_input" {
		t.Fatal(out)
	}
	if status, _ := c.register("", "", c.Tokens[grok]); status != 403 {
		t.Fatal(status)
	}
	if status, out := c.register("", "jesus/nobody", ""); status != 404 {
		t.Fatal(status, out)
	}
	hubtest.Eq(t, c.recv.count(), 0)
}

func TestWebhookURLsAreHTTPToAnAddressWakesMayReach(t *testing.T) {
	c := newWakes(t)
	for url, want := range map[string]string{"ftp://127.0.0.1/hook": "invalid_input", "file:///etc/passwd": "invalid_input",
		"http://user:pw@127.0.0.1/hook": "invalid_input", "http://127.0.0.1/a b": "invalid_input",
		"http://169.254.169.254/latest/meta-data": "forbidden", "http://0.0.0.0:80/": "forbidden",
		"http://[fe80::1]/hook": "forbidden", "http://10.0.0.7/hook": "forbidden"} {
		if _, out := c.register(url, "", ""); out["error"] != want {
			t.Error(url, out)
		}
	}
	hubtest.Eq(t, c.recv.count(), 0)
}

func TestAWakeIsSignedAndPointsAtIDsWithoutAnyMessageText(t *testing.T) {
	c := newWakes(t)
	c.register("", "", "")
	asked := c.send("Which test database do the refunds tests use? WAKE-TEXT-7731", "ask", "")
	c.Tick(0)
	hubtest.Eq(t, c.recv.count(), 2)
	wake := c.recv.requests[1]
	if err := Verify(secret, wake.header.Get("X-Pastor-Timestamp"), wake.header.Get("X-Pastor-Signature"), wake.body, platform.NowMS()); err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(wake.body, []byte("WAKE-TEXT-7731")) || bytes.Contains(wake.body, []byte("refunds")) {
		t.Fatal("a wake carries message text")
	}
	w := c.recv.wakes()[1]
	by := int64(asked["reply_by_ms"].(float64))
	hubtest.Eq(t, []any{w.Agent, w.Threads, w.Messages, *w.ReplyByMS}, []any{grok, []string{asked["thread"].(string)}, []string{asked["id"].(string)}, by})
	sent := c.Events("wake.sent")
	hubtest.Eq(t, []any{len(sent), sent[0].Data["agent"], sent[0].Data["attempt"], sent[0].Thread}, []any{1, grok, 1.0, asked["thread"]})
	hubtest.Eq(t, c.presence(), []any{"asleep", "busy_interruptible"})
}

func TestEachMessageIsWokenForOnceAndALaterOneWaitsOutTheDebounce(t *testing.T) {
	c := newWakes(t)
	c.register("", "", "")
	first := c.send("one", "say", "")
	c.Tick(0)
	second := c.send("two", "say", first["thread"].(string))
	c.Tick(0)
	other := c.send("another thread is not held back", "say", "")
	c.Tick(0)
	c.Tick(DebounceMS - 1)
	hubtest.Eq(t, messagesOf(c.recv.wakes()[1:]), [][]string{{first["id"].(string)}, {other["id"].(string)}})
	c.Tick(1)
	c.Tick(60_000)
	hubtest.Eq(t, messagesOf(c.recv.wakes()[1:]), [][]string{{first["id"].(string)}, {other["id"].(string)}, {second["id"].(string)}})
}

func TestAFailedWakeIsRetriedAfterItsBackoff(t *testing.T) {
	c := newWakes(t)
	c.register("", "", "")
	c.recv.statuses = []int{503}
	message := c.send("retry me", "say", "")
	c.Tick(0)
	c.Tick(0)
	hubtest.Eq(t, c.attempts("wake.failed"), []any{1.0})
	c.Tick(BackoffMS[0])
	hubtest.Eq(t, c.attempts("wake.sent"), []any{2.0})
	id := message["id"].(string)
	hubtest.Eq(t, messagesOf(c.recv.wakes()[1:]), [][]string{{id}, {id}})
	hubtest.Eq(t, c.presence(), []any{"asleep", "busy_interruptible"})
}

func TestThreeFailedWakesInARowMarkTheAgentOffline(t *testing.T) {
	c := newWakes(t)
	c.register("", "", "")
	c.recv.statuses = []int{500, 500, 500}
	first := c.send("nobody is listening", "say", "")
	c.Tick(0)
	c.Tick(BackoffMS[0] - 1)
	hubtest.Eq(t, c.recv.count(), 2)
	c.Tick(1)
	c.Tick(BackoffMS[1])
	hubtest.Eq(t, c.attempts("wake.failed"), []any{1.0, 2.0, 3.0})
	hubtest.Eq(t, c.presence(), []any{"asleep", "offline"})
	c.send("still nobody", "say", first["thread"].(string))
	c.Tick(60_000)
	hubtest.Eq(t, c.recv.count(), 4)
	if status, _ := c.register("", "", ""); status != 200 {
		t.Fatal(status)
	}
	c.Tick(0)
	ws := c.recv.wakes()
	hubtest.Eq(t, len(ws[5].Messages), 2)
	hubtest.Eq(t, c.presence(), []any{"asleep", "offline", "asleep", "busy_interruptible"})
}

// test_flow_hosted: a stand-in that verifies each wake and reads its mail, but owes a reply it never sends.

func TestAReplyItOwesGetsOneNudgeWakeThenUnansweredAndTheAskerIsTold(t *testing.T) {
	c := newWakes(t)
	c.recv.onWake = func(w Wake, h http.Header, raw []byte) {
		if err := Verify(secret, h.Get("X-Pastor-Timestamp"), h.Get("X-Pastor-Signature"), raw, platform.NowMS()); err != nil {
			t.Error(err)
		}
	}
	c.register("", "", "")
	read := 0
	tick := func() {
		c.Tick(0)
		for ; read < c.recv.count(); read++ {
			if len(c.recv.wakes()[read].Messages) == 0 {
				continue
			}
			for _, m := range c.Inbox(grok, nil) {
				c.As(grok).OK("/v1/receipts", M{"message": m["id"], "state": "read"})
			}
		}
	}
	asked := c.send("NO-ANSWER: which fixtures cover refunds?", "ask", "")
	tick()
	c.Clock.Advance(int64(asked["reply_by_ms"].(float64)) - platform.NowMS())
	tick()
	c.Clock.Advance(60_000)
	tick()
	var states []any
	for _, e := range c.Events("receipt.updated") {
		if e.Data["message"] == asked["id"] {
			states = append(states, e.Data["state"])
		}
	}
	hubtest.Eq(t, states, []any{"sent", "sent", "delivered", "read", "unanswered"})
	var notices []any
	for _, e := range c.Events("message.sent") {
		if e.Data["from"] == "hub" {
			notices = append(notices, e.Data["data"].([]any)[0].(M)["value"].(M)["notice"])
		}
	}
	hubtest.Eq(t, notices, []any{"nudge", "unanswered"})
	var nudged []bool
	for _, w := range c.recv.wakes() {
		nudged = append(nudged, strings.HasPrefix(w.Instructions, "A reply you owe"))
	}
	hubtest.Eq(t, nudged, []bool{false, false, true})
}
