package daemon

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// call is one request the daemon made to the hub, as the test proxy saw it.
type hubCall struct {
	Path, Agent string
	Body        M
}

// fixture is a real hub behind a proxy that records each call the daemons make and can answer for the hub with
// a failure, the way the reference's FakeHub let its tests watch and break the link.
type fixture struct {
	t      *testing.T
	hub    *hubtest.Hub
	proxy  *httptest.Server
	mu     sync.Mutex
	calls  []hubCall
	fail   map[string]int
	lastID []string
	tokens map[string]string
	cancel []context.CancelFunc
}

// TestMain sets what the whole package shares once: the log level, and the hub's task lease and work slice,
// which the hub reads from the environment. A test that sets one itself calls newHeldSettings and runs alone.
func TestMain(m *testing.M) {
	os.Setenv("PASTOR_LOG", os.Getenv("TEST_LOG"))
	os.Setenv("PASTOR_TASK_LEASE_S", "300")
	os.Setenv("PASTOR_SLICE_S", "900")
	os.Exit(m.Run())
}

func newFixture(t *testing.T, owners ...string) *fixture {
	f := &fixture{t: t, hub: hubtest.Start(t, owners, components.Register), fail: map[string]int{},
		tokens: map[string]string{}}
	target, _ := url.Parse(f.hub.URL)
	proxy := httputil.NewSingleHostReverseProxy(target)
	proxy.FlushInterval = -1
	f.proxy = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		r.Body = io.NopCloser(bytes.NewReader(raw))
		var body M
		json.Unmarshal(raw, &body)
		agent := f.agentOf(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		f.mu.Lock()
		f.calls = append(f.calls, hubCall{r.URL.EscapedPath(), agent, body})
		status := f.fail[r.URL.EscapedPath()]
		if r.URL.Path == "/v1/events" {
			ctx, cancel := context.WithCancel(r.Context())
			f.cancel = append(f.cancel, cancel)
			f.lastID = append(f.lastID, r.Header.Get("Last-Event-ID"))
			r = r.WithContext(ctx)
		}
		f.mu.Unlock()
		if status != 0 {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(status)
			fmt.Fprintf(w, `{"error": "internal_error", "message": "failed by the test", "hint": ""}`)
			return
		}
		proxy.ServeHTTP(w, r)
	}))
	t.Cleanup(f.proxy.Close)
	t.Cleanup(f.dropStreams)
	return f
}

func (f *fixture) agentOf(token string) string {
	if token == "" {
		return ""
	}
	agent := ""
	f.hub.DB.Read(func(tx *store.Tx) error {
		if c, err := access.Authenticate(tx, token); err == nil && c != nil {
			agent = c.Agent
		}
		return nil
	})
	return agent
}

func (f *fixture) failing(path string, status int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if status == 0 {
		delete(f.fail, path)
	} else {
		f.fail[path] = status
	}
}

func (f *fixture) dropStreams() {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, c := range f.cancel {
		c()
	}
	f.cancel = nil
}

// called lists the calls to path, by agent when one is named.
func (f *fixture) called(path string, agent ...string) []hubCall {
	f.mu.Lock()
	defer f.mu.Unlock()
	var out []hubCall
	for _, c := range f.calls {
		if c.Path == path && (len(agent) == 0 || c.Agent == agent[0]) {
			out = append(out, c)
		}
	}
	return out
}

// signals lists the presence signals an agent sent, in order.
func (f *fixture) signals(agent string) []string {
	var out []string
	for _, c := range f.called("/v1/agents/signal", agent) {
		out = append(out, str(c.Body["signal"]))
	}
	return out
}

func (f *fixture) registered() []string {
	seen := map[string]bool{}
	var out []string
	for _, c := range f.called("/v1/agents/register") {
		if a := str(c.Body["agent"]); !seen[a] {
			seen[a] = true
			out = append(out, a)
		}
	}
	return out
}

// receipts lists the receipt updates the daemons sent, of a state.
func (f *fixture) receipts(state string, agent ...string) []M {
	var out []M
	for _, c := range f.called("/v1/receipts", agent...) {
		if str(c.Body["state"]) == state {
			out = append(out, c.Body)
		}
	}
	return out
}

func waitFor[T any](t *testing.T, timeout time.Duration, probe func() (T, bool)) T {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for {
		if v, ok := probe(); ok {
			return v
		}
		if time.Now().After(deadline) {
			t.Fatalf("condition not met within %v", timeout)
		}
		time.Sleep(30 * time.Millisecond)
	}
}

func eventually(t *testing.T, timeout time.Duration, probe func() bool) {
	t.Helper()
	waitFor(t, timeout, func() (bool, bool) { return true, probe() })
}

const sender = "jesus/codex#01a1"

// send posts a message as another person's agent in space demo, as the reference's FakeHub.message did.
func (f *fixture) send(from string, to []any, text string, extra M) M {
	f.t.Helper()
	owner, _, _ := strings.Cut(from, "/")
	space := "demo"
	if s := str(extra["space"]); s != "" {
		space = s
	}
	token := f.token(owner, from, space)
	body := M{"id": platform.NewID(""), "from": from, "to": to, "act": "ask", "text": text, "urgency": "interrupt"}
	for k, v := range extra {
		if k != "space" {
			body[k] = v
		}
	}
	status, answer := f.hub.Post("/v1/send", body, token)
	if status != 200 {
		f.t.Fatalf("send: %d %v", status, answer)
	}
	return obj(answer["message"])
}

func (f *fixture) token(owner, agent, space string) string {
	key := agent + "|" + space
	f.mu.Lock()
	t, ok := f.tokens[key]
	f.mu.Unlock()
	if ok {
		return t
	}
	t = f.hub.Register(owner, agent, space, "")
	f.hub.OK("/v1/agents/signal", M{"signal": "session_start"}, t)
	f.mu.Lock()
	f.tokens[key] = t
	f.mu.Unlock()
	return t
}

func toAgent(agent string) []any { return []any{M{"kind": "agent", "id": agent}} }

// laptop is one daemon serving its local API, as the reference's LocalDaemon.
type laptop struct {
	t      *testing.T
	d      *Daemon
	srv    *Server
	home   string
	closed bool
	mu     sync.Mutex
}

func (f *fixture) laptop(owner, home, space string, linger float64) *laptop {
	return f.laptopWith(owner, home, Options{LingerS: linger, Space: space})
}

func (f *fixture) laptopWith(owner, home string, o Options) *laptop {
	f.t.Helper()
	if home == "" {
		home = f.t.TempDir()
	}
	if o.Tick == 0 {
		o.Tick = 100 * time.Millisecond
	}
	if o.Flush == 0 {
		o.Flush = 50 * time.Millisecond
	}
	url := f.proxy.URL
	d, err := New(owner, f.hub.Owner[owner], url, home, o)
	if err != nil {
		f.t.Fatal(err)
	}
	srv, err := Listen(d, 0)
	if err != nil {
		f.t.Fatal(err)
	}
	go srv.Serve()
	d.Start()
	l := &laptop{t: f.t, d: d, srv: srv, home: home}
	f.t.Cleanup(l.close)
	return l
}

func (l *laptop) close() {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.closed {
		return
	}
	l.closed = true
	l.d.Close()
	l.srv.Close()
}

// idle waits for the work goroutine to have nothing left to do, since a job it is already running was handed to
// it before this one.
func (l *laptop) idle() {
	l.d.work.Ask(func() (any, error) { return nil, nil })
}

func (l *laptop) request(method, route string, body any, query url.Values) (int, []byte) {
	l.t.Helper()
	status, raw, err := l.try(method, route, body, query)
	if err != nil {
		l.t.Fatalf("%s %s: %v", method, route, err)
	}
	return status, raw
}

// try is a request that may outlive its test, such as a parked waiter, so it never fails the test itself.
func (l *laptop) try(method, route string, body any, query url.Values) (int, []byte, error) {
	var reader io.Reader
	if method != "GET" {
		raw, _ := json.Marshal(body)
		reader = bytes.NewReader(raw)
	}
	r, _ := http.NewRequest(method, l.srv.URL+route+"?"+query.Encode(), reader)
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set(client.KeyHeader, l.srv.Key)
	resp, err := (&http.Client{Timeout: 30 * time.Second}).Do(r)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	return resp.StatusCode, raw, err
}

// background calls a hook that may still be waiting when the test ends; its answer, if any, comes on the channel.
func (l *laptop) background(route string, body M, harness string) chan any {
	done := make(chan any, 1)
	go func() {
		_, raw, err := l.try("POST", route, body, url.Values{"harness": {harness}})
		if err != nil {
			return
		}
		if route == "/hook/wait" {
			done <- string(raw)
			return
		}
		var out M
		json.Unmarshal(raw, &out)
		done <- out
	}()
	return done
}

// hook calls a hook route as the harness would; /hook/wait answers text, the others JSON.
func (l *laptop) hook(route string, body M, harness string, query ...string) any {
	l.t.Helper()
	q := url.Values{"harness": {harness}}
	for i := 0; i+1 < len(query); i += 2 {
		q.Set(query[i], query[i+1])
	}
	_, raw := l.request("POST", route, body, q)
	if route == "/hook/wait" {
		return string(raw)
	}
	var out M
	if err := json.Unmarshal(raw, &out); err != nil {
		l.t.Fatalf("%s answered %q", route, raw)
	}
	return out
}

func (l *laptop) local(tool string, args, caller M) (int, M) {
	l.t.Helper()
	status, raw := l.request("POST", "/local/"+tool, M{"caller": caller, "arguments": args}, nil)
	var out M
	json.Unmarshal(raw, &out)
	return status, out
}

func context_(reply any) string {
	return str(obj(obj(reply)["hookSpecificOutput"])["additionalContext"])
}

func denial(reply any) string {
	return str(obj(obj(reply)["hookSpecificOutput"])["permissionDecisionReason"])
}

func git(t *testing.T, dir string, args ...string) string {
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

func write(t *testing.T, path, text string) {
	t.Helper()
	os.MkdirAll(filepath.Dir(path), 0o755)
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}
