// Package hubtest starts a real hub on a temporary database for component tests, the way the reference's
// tests/support.py LiveHub does: owners with owner and frontend tokens, HTTP helpers, the event stream and ticks.
package hubtest

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = map[string]any

type Hub struct {
	T        *testing.T
	Hub      *hub.Hub
	DB       *store.DB
	URL      string
	Owner    map[string]string
	Frontend map[string]string
}

// quiet turns the log off for the whole test binary unless the person set one, once and without t.Setenv,
// which a test that calls t.Parallel may not use.
var quiet = sync.OnceFunc(func() {
	if os.Getenv("PASTOR_LOG") == "" {
		os.Setenv("PASTOR_LOG", "off")
	}
})

// Start serves a hub with the given components and founding owners (jesus and jan when none are named).
func Start(t *testing.T, owners []string, register ...func(*hub.Hub)) *Hub {
	t.Helper()
	quiet()
	if len(owners) == 0 {
		owners = []string{"jesus", "jan"}
	}
	dir := t.TempDir()
	db, err := store.Open(filepath.Join(dir, "hub.db"))
	if err != nil {
		t.Fatal(err)
	}
	h := hub.New(db)
	h.PingS = 200 * time.Millisecond
	for _, r := range register {
		r(h)
	}
	tokens, err := hub.BootstrapOwners(db, filepath.Join(dir, "tokens.json"), owners)
	if err != nil {
		t.Fatal(err)
	}
	url, ln, err := h.Listen("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go h.Serve(ln, 0)
	t.Cleanup(func() { h.Close(); db.Close() })
	out := &Hub{T: t, Hub: h, DB: db, URL: url, Owner: map[string]string{}, Frontend: map[string]string{}}
	for owner, tok := range tokens {
		out.Owner[owner], out.Frontend[owner] = tok.Owner, tok.Frontend
	}
	return out
}

func Clock(t *testing.T, ms int64) platform.FakeClock {
	c := platform.SetFakeClock(ms)
	t.Cleanup(c.Stop)
	return c
}

func (h *Hub) Call(method, path string, body any, token string) (int, []byte) {
	h.T.Helper()
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			h.T.Fatal(err)
		}
		reader = bytes.NewReader(raw)
	}
	r, _ := http.NewRequest(method, h.URL+path, reader)
	if token != "" {
		r.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		h.T.Fatal(err)
	}
	defer resp.Body.Close()
	var buf bytes.Buffer
	buf.ReadFrom(resp.Body)
	return resp.StatusCode, buf.Bytes()
}

func decode[T any](h *Hub, raw []byte) T {
	var v T
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &v); err != nil {
			h.T.Fatalf("answer is not JSON: %s", raw)
		}
	}
	return v
}

func (h *Hub) Post(path string, body any, token string) (int, M) {
	h.T.Helper()
	status, raw := h.Call("POST", path, body, token)
	return status, decode[M](h, raw)
}

func (h *Hub) Put(path string, body any, token string) (int, M) {
	h.T.Helper()
	status, raw := h.Call("PUT", path, body, token)
	return status, decode[M](h, raw)
}

func (h *Hub) Get(path, token string) (int, M) {
	h.T.Helper()
	status, raw := h.Call("GET", path, nil, token)
	return status, decode[M](h, raw)
}

func (h *Hub) GetList(path, token string) (int, []M) {
	h.T.Helper()
	status, raw := h.Call("GET", path, nil, token)
	if status != 200 {
		return status, nil
	}
	return status, decode[[]M](h, raw)
}

// OK posts (or gets, when body is nil) and fails the test unless the answer is 200.
func (h *Hub) OK(path string, body any, token string) M {
	h.T.Helper()
	var status int
	var out M
	if body == nil {
		status, out = h.Get(path, token)
	} else {
		status, out = h.Post(path, body, token)
	}
	if status != 200 {
		h.T.Fatalf("%s: %d %v", path, status, out)
	}
	return out
}

func (h *Hub) Register(owner, agent, space, kind string) string {
	h.T.Helper()
	if space == "" {
		space = "demo"
	}
	if kind == "" {
		kind = "local_harness"
	}
	out := h.OK("/v1/agents/register", M{"agent": agent, "owner": owner, "space": space, "kind": kind}, h.Owner[owner])
	return out["token"].(string)
}

func (h *Hub) Tick() { h.Hub.Tick() }

type Logged struct {
	ID     string
	Space  string
	Type   string
	Actor  string
	Thread string
	Data   M
}

func (h *Hub) Events(types ...string) []Logged {
	h.T.Helper()
	want := map[string]bool{}
	for _, t := range types {
		want[t] = true
	}
	var out []Logged
	err := h.DB.Read(func(tx *store.Tx) error {
		rows, err := tx.Query(`SELECT id, space, type, actor, coalesce(thread, ''), data FROM events ORDER BY id`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var e Logged
			var data string
			if err := rows.Scan(&e.ID, &e.Space, &e.Type, &e.Actor, &e.Thread, &data); err != nil {
				return err
			}
			if len(want) == 0 || want[e.Type] {
				json.Unmarshal([]byte(data), &e.Data)
				out = append(out, e)
			}
		}
		return rows.Err()
	})
	if err != nil {
		h.T.Fatal(err)
	}
	return out
}

func (h *Hub) Scalar(query string, args ...any) any {
	h.T.Helper()
	var v any
	if err := h.DB.Read(func(tx *store.Tx) error { return tx.QueryRow(query, args...).Scan(&v) }); err != nil {
		h.T.Fatalf("%s: %v", query, err)
	}
	if b, ok := v.([]byte); ok {
		return string(b)
	}
	return v
}

func (h *Hub) Write(fn func(tx *store.Tx) error) {
	h.T.Helper()
	if err := h.DB.Write(fn); err != nil {
		h.T.Fatal(err)
	}
}

type Frame struct {
	Ping  bool
	ID    string
	Event *Logged
}

type Stream struct {
	h      *Hub
	space  string // where the caller sees a marker: the stream's repository, or "" for the network
	resp   *http.Response
	cancel context.CancelFunc
	once   sync.Once
	lines  chan string
}

// Stream opens GET /v1/events. Frames come back with Next; a read that waits longer than wait fails with ok false.
func (h *Hub) Stream(token, lastID, space string) *Stream {
	h.T.Helper()
	path := "/v1/events"
	if space != "" {
		path += "?space=" + space
	}
	ctx, cancel := context.WithCancel(context.Background())
	r, _ := http.NewRequestWithContext(ctx, "GET", h.URL+path, nil)
	r.Header.Set("Authorization", "Bearer "+token)
	if lastID != "" {
		r.Header.Set("Last-Event-ID", lastID)
	}
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		cancel()
		h.T.Fatal(err)
	}
	s := &Stream{h: h, space: space, resp: resp, cancel: cancel, lines: make(chan string, 1000)}
	if space == "" {
		h.DB.Read(func(tx *store.Tx) error {
			return tx.QueryRow(`SELECT coalesce(space, '') FROM agents WHERE token_hash = ?`, platform.SHA256(token)).Scan(&s.space)
		})
	}
	go func() {
		defer close(s.lines)
		sc := bufio.NewScanner(resp.Body)
		sc.Buffer(make([]byte, 1<<20), 1<<22)
		for sc.Scan() {
			s.lines <- sc.Text()
		}
	}()
	h.T.Cleanup(s.Close)
	return s
}

// Close ends the stream. It may be called more than once and never waits: cancelling the request unblocks
// the reader, and the body is closed behind it.
func (s *Stream) Close() {
	s.once.Do(func() {
		s.cancel()
		go s.resp.Body.Close()
	})
}

// Next reads one frame. ended is true when the hub closed the stream; ok is false when nothing came within wait.
func (s *Stream) Next(wait time.Duration) (f Frame, ok, ended bool) {
	timer := time.NewTimer(wait)
	defer timer.Stop()
	got := false
	for {
		select {
		case line, open := <-s.lines:
			if !open {
				return f, got, true
			}
			switch {
			case line == "":
				if got {
					return f, true, false
				}
			case strings.HasPrefix(line, ":"):
				f.Ping, got = true, true
			case strings.HasPrefix(line, "id: "):
				f.ID, got = line[4:], true
			case strings.HasPrefix(line, "data: "):
				var e struct {
					ID, Space, Type, Actor string
					Thread                 *string
					Data                   M
				}
				json.Unmarshal([]byte(line[6:]), &e)
				l := &Logged{ID: e.ID, Space: e.Space, Type: e.Type, Actor: e.Actor, Data: e.Data}
				if e.Thread != nil {
					l.Thread = *e.Thread
				}
				f.Event, got = l, true
			}
		case <-timer.C:
			return f, false, false
		}
	}
}

// NextEvent skips pings and returns the next event, failing the test after wait.
func (s *Stream) NextEvent(t *testing.T, wait time.Duration) Logged {
	t.Helper()
	deadline := time.Now().Add(wait)
	for {
		f, ok, ended := s.Next(time.Until(deadline))
		if ended || !ok {
			t.Fatalf("no event within %v (ended %v)", wait, ended)
		}
		if f.Event != nil {
			return *f.Event
		}
	}
}

// Until appends a marker event the stream's caller sees (in its repository, or member-wide in the network
// space) and reads events up to it. It reports whether the hub ended the stream first. Every event logged
// before the marker was considered for the stream, so one left out of what it returns was filtered, not late.
func (s *Stream) Until() ([]Logged, bool) {
	s.h.T.Helper()
	space, typ := s.space, "agent.left"
	if space == "" {
		space, typ = access.Network, "network.sharing"
	}
	var marker string
	s.h.Write(func(tx *store.Tx) error {
		e, err := events.Append(tx, space, typ, access.Hub, "", M{"marker": true})
		marker = e.ID
		return err
	})
	var seen []Logged
	deadline := time.Now().Add(5 * time.Second)
	for {
		f, ok, ended := s.Next(time.Until(deadline))
		switch {
		case ended:
			return seen, true
		case !ok:
			s.h.T.Fatalf("the stream never reached marker %s", marker)
		case f.Event != nil && f.Event.ID == marker:
			return seen, false
		case f.Event != nil:
			seen = append(seen, *f.Event)
		}
	}
}

// CoverCharts runs the package's tests, then fails the run if a move it names was never taken. Each name is
// a chart, a chart:state or a chart:state:EVENT, and one starting with "-" leaves those moves out. A run
// narrowed with -run skips the check, since it takes only some moves on purpose.
func CoverCharts(m interface{ Run() int }, names ...string) {
	code := m.Run()
	if f := flag.Lookup("test.run"); code == 0 && (f == nil || f.Value.String() == "") {
		in := func(move, name string) bool { return move == name || strings.HasPrefix(move, name+":") }
		var missing []string
		for _, move := range chart.Untaken() {
			wanted := false
			for _, n := range names {
				if left, ok := strings.CutPrefix(n, "-"); ok && in(move, left) {
					wanted = false
					break
				} else if !ok && in(move, n) {
					wanted = true
				}
			}
			if wanted {
				missing = append(missing, move)
			}
		}
		if len(missing) > 0 {
			os.Stderr.WriteString("chart moves no test took:\n  " + strings.Join(missing, "\n  ") + "\n")
			code = 1
		}
	}
	os.Exit(code)
}
