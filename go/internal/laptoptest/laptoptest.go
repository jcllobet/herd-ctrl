// Package laptoptest runs a real hub and laptop daemons serving their local API, for the tests of the packages
// around the daemon: the local MCP server, the negotiator, pastor install and the adapters.
package laptoptest

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = map[string]any

// Call is one request a daemon made to the hub, as the proxy saw it.
type Call struct {
	Path, Agent string
	Body        M
}

// Hub is a real hub behind a proxy that records each call the daemons make.
type Hub struct {
	*hubtest.Hub
	Proxy  string
	mu     sync.Mutex
	calls  []Call
	tokens map[string]string
}

// Start serves a hub with every component for owners (jesus and jan when none are named).
func Start(t *testing.T, owners ...string) *Hub {
	h := &Hub{Hub: hubtest.Start(t, owners, components.Register), tokens: map[string]string{}}
	target, _ := url.Parse(h.URL)
	proxy := httputil.NewSingleHostReverseProxy(target)
	proxy.FlushInterval = -1
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		r.Body = io.NopCloser(bytes.NewReader(raw))
		var body M
		json.Unmarshal(raw, &body)
		agent := h.agentOf(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		h.mu.Lock()
		h.calls = append(h.calls, Call{r.URL.EscapedPath(), agent, body})
		h.mu.Unlock()
		proxy.ServeHTTP(w, r)
	}))
	t.Cleanup(srv.CloseClientConnections)
	t.Cleanup(srv.Close)
	h.Proxy = srv.URL
	return h
}

func (h *Hub) agentOf(token string) string {
	if token == "" {
		return ""
	}
	agent := ""
	h.DB.Read(func(tx *store.Tx) error {
		if c, err := access.Authenticate(tx, token); err == nil && c != nil {
			agent = c.Agent
		}
		return nil
	})
	return agent
}

// Called lists the calls to path.
func (h *Hub) Called(path string) []Call {
	h.mu.Lock()
	defer h.mu.Unlock()
	var out []Call
	for _, c := range h.calls {
		if c.Path == path {
			out = append(out, c)
		}
	}
	return out
}

// Token registers agent for owner in space once, with a session_start, and returns its token.
func (h *Hub) Token(owner, agent, space string) string {
	key := agent + "|" + space
	h.mu.Lock()
	tok, ok := h.tokens[key]
	h.mu.Unlock()
	if ok {
		return tok
	}
	tok = h.Register(owner, agent, space, "")
	h.OK("/v1/agents/signal", M{"signal": "session_start"}, tok)
	h.mu.Lock()
	h.tokens[key] = tok
	h.mu.Unlock()
	return tok
}

// Send sends a message from a registered peer agent and returns it as the hub stored it.
func (h *Hub) Send(from string, to []any, text string, extra M) M {
	h.T.Helper()
	owner, _, _ := strings.Cut(from, "/")
	space := "demo"
	if s, _ := extra["space"].(string); s != "" {
		space = s
	}
	body := M{"id": platform.NewID(""), "from": from, "to": to, "act": "ask", "text": text, "urgency": "interrupt"}
	for k, v := range extra {
		if k != "space" {
			body[k] = v
		}
	}
	status, answer := h.Post("/v1/send", body, h.Token(owner, from, space))
	if status != 200 {
		h.T.Fatalf("send: %d %v", status, answer)
	}
	m, _ := answer["message"].(M)
	return m
}

// Signals lists the presence signals agent sent, oldest first.
func (h *Hub) Signals(agent string) []string {
	var out []string
	for _, c := range h.Called("/v1/agents/signal") {
		if c.Agent == agent {
			s, _ := c.Body["signal"].(string)
			out = append(out, s)
		}
	}
	return out
}

// Receipts lists the receipt updates the daemons sent in state.
func (h *Hub) Receipts(state string) []M {
	var out []M
	for _, c := range h.Called("/v1/receipts") {
		if c.Body["state"] == state {
			out = append(out, c.Body)
		}
	}
	return out
}

// Laptop is one daemon serving its local API on 127.0.0.1.
type Laptop struct {
	T      *testing.T
	D      *daemon.Daemon
	Srv    *daemon.Server
	Home   string
	URL    string
	Key    string
	once   sync.Once
	closed bool
}

// Laptop starts owner's daemon against the hub's proxy, in home (a fresh folder when empty). A test that does
// not say otherwise gets the short intervals: nothing here waits for production's 2 s between passes.
func (h *Hub) Laptop(owner, home string, o daemon.Options) *Laptop {
	h.T.Helper()
	if home == "" {
		home = h.T.TempDir()
	}
	Quick(&o)
	d, err := daemon.New(owner, h.Owner[owner], h.Proxy, home, o)
	if err != nil {
		h.T.Fatal(err)
	}
	srv, err := daemon.Listen(d, 0)
	if err != nil {
		h.T.Fatal(err)
	}
	if err := client.WriteRecord(home, srv.URL, owner); err != nil {
		h.T.Fatal(err)
	}
	go srv.Serve()
	d.Start()
	l := &Laptop{T: h.T, D: d, Srv: srv, Home: home, URL: srv.URL, Key: srv.Key}
	h.T.Cleanup(l.Close)
	return l
}

// Quick fills the intervals a test waits on with short ones, leaving any the test set itself.
func Quick(o *daemon.Options) {
	if o.Tick == 0 {
		o.Tick = 100 * time.Millisecond
	}
	if o.Flush == 0 {
		o.Flush = 50 * time.Millisecond
	}
}

func (l *Laptop) Close() {
	l.once.Do(func() {
		l.D.Close()
		l.Srv.Close()
	})
}

// Request sends one request to the daemon with its key.
func (l *Laptop) Request(method, route string, body any, query url.Values) (int, []byte, error) {
	var reader io.Reader
	if method != "GET" {
		raw, _ := json.Marshal(body)
		reader = bytes.NewReader(raw)
	}
	r, _ := http.NewRequest(method, l.URL+route+"?"+query.Encode(), reader)
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set(client.KeyHeader, l.Key)
	resp, err := (&http.Client{Timeout: 40 * time.Second}).Do(r)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	return resp.StatusCode, raw, err
}

// Hook calls a hook route as harness would; /hook/wait answers text, the others JSON.
func (l *Laptop) Hook(route string, body M, harness string, query ...string) any {
	l.T.Helper()
	q := url.Values{"harness": {harness}}
	for i := 0; i+1 < len(query); i += 2 {
		q.Set(query[i], query[i+1])
	}
	_, raw, err := l.Request("POST", route, body, q)
	if err != nil {
		l.T.Fatalf("%s: %v", route, err)
	}
	if route == "/hook/wait" {
		return string(raw)
	}
	var out M
	if err := json.Unmarshal(raw, &out); err != nil {
		l.T.Fatalf("%s answered %q", route, raw)
	}
	return out
}

// Local calls one local MCP tool route.
func (l *Laptop) Local(tool string, args, caller M) (int, M) {
	l.T.Helper()
	status, raw, err := l.Request("POST", "/local/"+tool, M{"caller": caller, "arguments": args}, nil)
	if err != nil {
		l.T.Fatalf("/local/%s: %v", tool, err)
	}
	var out M
	json.Unmarshal(raw, &out)
	return status, out
}

// Agent is the agent id a session of this laptop's owner gets.
func (l *Laptop) Agent(harness, sessionID string) string {
	return daemon.AgentID(l.D.Owner, harness, sessionID)
}

// WaitFor polls probe until it answers ok, failing the test after timeout.
func WaitFor[T any](t *testing.T, timeout time.Duration, probe func() (T, bool)) T {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for {
		if v, ok := probe(); ok {
			return v
		}
		if time.Now().After(deadline) {
			t.Fatalf("timed out after %s", timeout)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// Eventually polls done until it is true, failing the test after timeout.
func Eventually(t *testing.T, timeout time.Duration, done func() bool) {
	t.Helper()
	WaitFor(t, timeout, func() (bool, bool) { return true, done() })
}

// Git runs git in dir and fails the test when it fails.
func Git(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GIT_CONFIG_NOSYSTEM=1")
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

// Live says whether the hub holds agent present: registered and not offline.
func (h *Hub) Live(agent string) bool {
	presence := ""
	h.DB.Read(func(tx *store.Tx) error {
		tx.QueryRow("SELECT presence FROM agents WHERE id = ?", agent).Scan(&presence)
		return nil
	})
	return presence != "" && presence != "offline"
}
