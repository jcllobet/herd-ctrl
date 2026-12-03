// Package hub is the HTTP front door. Each component contributes a route table and ticks; the hub checks the
// token, the caller's role, the body's schema and the repository the request concerns before any handler runs.
package hub

import (
	"cmp"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const MaxBody = 1 << 20

var Roles = map[string]bool{"owner": true, "agent": true, "hosted": true, "frontend": true}

// Scope names the repository a request concerns. Network and Own are fixed; the others read it from the
// request. When the caller is refused for that repository, a scope with a missing answer gives it instead
// of forbidden, so a caller cannot tell a thing it may not see from one that does not exist.
type Scope struct {
	kind    int
	repo    func(tx *store.Tx, ctx *Ctx) (string, error)
	missing func(ctx *Ctx) error
}

var (
	Network = Scope{kind: 1}
	Own     = Scope{kind: 2} // the agent token's own repository
)

// ByFunc reads the repository with repo; missing, when not nil, answers a refused caller.
func ByFunc(repo func(tx *store.Tx, ctx *Ctx) (string, error), missing func(ctx *Ctx) error) Scope {
	return Scope{kind: 3, repo: repo, missing: missing}
}

// ByRow is the repository of the row an id names: query selects that row's space by the id (as ?1), and
// missing is the answer for an id with no row, or one the caller may not see.
func ByRow(query string, id func(ctx *Ctx) string, missing func(id string) error) Scope {
	return ByFunc(func(tx *store.Tx, ctx *Ctx) (string, error) {
		var space string
		err := tx.QueryRow(query, id(ctx)).Scan(&space)
		if errors.Is(err, sql.ErrNoRows) {
			return "", missing(id(ctx))
		}
		return space, err
	}, func(ctx *Ctx) error { return missing(id(ctx)) })
}

// Named is the repository the request names, else the caller's own, else the network.
func Named(name func(ctx *Ctx) string) Scope {
	return ByFunc(func(_ *store.Tx, ctx *Ctx) (string, error) {
		if named := name(ctx); named != "" {
			return NormalizeSpace(named), nil
		}
		return cmp.Or(ctx.Caller.Space, access.Network), nil
	}, nil)
}

// Param reads a path or query parameter.
func Param(name string) func(ctx *Ctx) string {
	return func(ctx *Ctx) string { return ctx.Query[name] }
}

// Field reads a string field of the body.
func Field(name string) func(ctx *Ctx) string {
	return func(ctx *Ctx) string {
		var body map[string]any
		ctx.Decode(&body)
		s, _ := body[name].(string)
		return s
	}
}

type Route struct {
	Method  string
	Path    string
	Roles   []string
	Scope   Scope
	Schema  string                      // body schema; required for POST and PUT, none for GET
	Handle  func(ctx *Ctx) (any, error) // JSON routes
	Stream  func(ctx *Ctx, w http.ResponseWriter, r *http.Request) error
	segment []string
}

type Ctx struct {
	Hub    *Hub
	DB     *store.DB
	Caller *access.Caller
	Query  map[string]string
	Repo   string
	Body   []byte
}

func (c *Ctx) Decode(v any) error { return json.Unmarshal(c.Body, v) }

// Write runs fn in one write transaction and answers what it returns.
func Write[T any](ctx *Ctx, fn func(*store.Tx) (T, error)) (any, error) {
	var out T
	err := ctx.DB.Write(func(tx *store.Tx) (err error) { out, err = fn(tx); return })
	return out, err
}

// Read runs fn in one read transaction and answers what it returns.
func Read[T any](ctx *Ctx, fn func(*store.Tx) (T, error)) (any, error) {
	var out T
	err := ctx.DB.Read(func(tx *store.Tx) (err error) { out, err = fn(tx); return })
	return out, err
}

type Tick struct {
	Name string
	Run  func(db *store.DB) error
}

// Audience is who on the event stream sees an event of a type. A type of event@1 no component declared is
// for Readers; a type outside event@1 is for nobody.
type Audience int

const (
	Readers Audience = iota // whoever reads the event's repository
	Members                 // every member of the network
	People                  // people who read the repository; in the network space, only the person it is by
	Talkers                 // readers whom the message's sender may still talk to; frontends see every one
)

type Hub struct {
	DB     *store.DB
	PingS  time.Duration
	routes []*Route
	exact  map[string]*Route
	hear   map[string]Audience
	ticks  []Tick
	stop   chan struct{}
	once   sync.Once
	srvMu  sync.Mutex
	srv    *http.Server
}

func New(db *store.DB) *Hub {
	h := &Hub{DB: db, PingS: 15 * time.Second, exact: map[string]*Route{}, hear: map[string]Audience{}, stop: make(chan struct{})}
	h.Add("hub", Route{Method: "GET", Path: "/v1/events", Roles: []string{"owner", "agent", "hosted", "frontend"},
		Scope: Named(Param("space")), Stream: h.events})
	return h
}

// Add registers a component's routes. A malformed or duplicate route is a build error, so it panics.
func (h *Hub) Add(component string, routes ...Route) {
	for i := range routes {
		r := routes[i]
		where := fmt.Sprintf("%s route %s %s", component, r.Method, r.Path)
		if r.Method != "GET" && r.Method != "POST" && r.Method != "PUT" || !strings.HasPrefix(r.Path, "/") {
			panic(where + ": method must be GET, POST or PUT and path must start with /")
		}
		if len(r.Roles) == 0 {
			panic(where + ": roles must not be empty")
		}
		for _, role := range r.Roles {
			if !Roles[role] {
				panic(where + ": unknown role " + role)
			}
		}
		if r.Scope.kind == 0 {
			panic(where + ": scope must be Network, Own, ByFunc, ByRow or Named")
		}
		if r.Scope.kind == Own.kind {
			for _, role := range r.Roles {
				if role != "agent" && role != "hosted" {
					panic(where + ": scope Own is for routes only agent and hosted tokens call")
				}
			}
		}
		if (r.Handle == nil) == (r.Stream == nil) {
			panic(where + ": set exactly one of Handle and Stream")
		}
		if r.Handle != nil && (r.Method != "GET") != (r.Schema != "") {
			panic(where + ": a POST or PUT route names its body schema, and a GET route names none")
		}
		if r.Schema != "" {
			if _, ok := contract.Schemas()[r.Schema]; !ok {
				panic(where + ": no schema " + r.Schema)
			}
		}
		key := r.Method + " " + r.Path
		for _, have := range h.routes {
			if have.Method+" "+have.Path == key {
				panic(key + " is defined twice")
			}
		}
		r.segment = strings.Split(r.Path, "/")
		h.routes = append(h.routes, &r)
		if !strings.Contains(r.Path, "{") {
			h.exact[key] = &r
		}
	}
}

func (h *Hub) AddTick(t ...Tick) { h.ticks = append(h.ticks, t...) }

// Hear declares who on the stream sees events of the given types.
func (h *Hub) Hear(a Audience, types ...string) {
	for _, t := range types {
		h.hear[t] = a
	}
}

// Routes lists every registered route, for coverage checks.
func (h *Hub) Routes() []*Route { return h.routes }

func (h *Hub) match(method, path string) (*Route, map[string]string) {
	if r, ok := h.exact[method+" "+path]; ok {
		return r, map[string]string{}
	}
	parts := strings.Split(path, "/")
next:
	for _, r := range h.routes {
		if r.Method != method || len(r.segment) != len(parts) || !strings.Contains(r.Path, "{") {
			continue
		}
		params := map[string]string{}
		for i, want := range r.segment {
			got := parts[i]
			if strings.HasPrefix(want, "{") && strings.HasSuffix(want, "}") && got != "" {
				v, err := url.PathUnescape(got)
				if err != nil {
					continue next
				}
				params[want[1:len(want)-1]] = v
			} else if want != got {
				continue next
			}
		}
		return r, params
	}
	return nil, nil
}

func (h *Hub) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	began := time.Now()
	status := h.serve(w, r)
	platform.Log("http.request", "method", r.Method, "path", r.URL.Path, "status", status,
		"ms", float64(time.Since(began).Microseconds())/1000)
}

func (h *Hub) serve(w http.ResponseWriter, r *http.Request) (status int) {
	rw := &trackedWriter{ResponseWriter: w}
	defer func() {
		if p := recover(); p != nil {
			platform.Log("http.failed", "path", r.URL.Path, "error", fmt.Sprint(p), "trace", string(debug.Stack()))
			status = fail(rw, &platform.Error{Code: "internal_error", Message: "the hub failed on this request",
				Hint: "The hub log has the details."})
		}
	}()
	if err := h.dispatch(rw, r); err != nil {
		var pe *platform.Error
		if !errors.As(err, &pe) {
			platform.Log("http.failed", "path", r.URL.Path, "error", err.Error())
			pe = &platform.Error{Code: "internal_error", Message: "the hub failed on this request", Hint: "The hub log has the details."}
		}
		return fail(rw, pe)
	}
	return 200
}

type trackedWriter struct {
	http.ResponseWriter
	wrote bool
}

func (t *trackedWriter) WriteHeader(code int) { t.wrote = true; t.ResponseWriter.WriteHeader(code) }
func (t *trackedWriter) Write(b []byte) (int, error) {
	t.wrote = true
	return t.ResponseWriter.Write(b)
}
func (t *trackedWriter) Flush() {
	if f, ok := t.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

func fail(w *trackedWriter, e *platform.Error) int {
	status := platform.Status[e.Code]
	if status == 0 {
		status = 500
	}
	if w.wrote {
		platform.Log("http.failed_after_response", "error", e.Code)
		return status
	}
	writeJSON(w, status, e)
	return status
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	body, _ := json.Marshal(v)
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	w.Write(body)
}

func bearer(r *http.Request) string {
	scheme, token, _ := strings.Cut(r.Header.Get("Authorization"), " ")
	if !strings.EqualFold(scheme, "bearer") {
		return ""
	}
	return strings.TrimSpace(token)
}

func (h *Hub) dispatch(w *trackedWriter, r *http.Request) error {
	token := bearer(r)
	if token == "" {
		return platform.Errorf("unauthorized", "Send the header Authorization: Bearer <token>.", "missing bearer token")
	}
	caller := access.Remembered(token)
	if caller == nil {
		if err := h.DB.Read(func(tx *store.Tx) (err error) { caller, err = access.Authenticate(tx, token); return }); err != nil {
			return err
		}
	}
	if caller == nil {
		return platform.Errorf("unauthorized", "Use a token from pastor serve --bootstrap-owner-tokens or from POST /v1/agents/register.",
			"unknown token")
	}
	query := map[string]string{}
	for k, v := range r.URL.Query() {
		query[k] = v[len(v)-1]
	}
	route, ctx, err := h.prepare(caller, r.Method, r.URL.EscapedPath(), query, func() ([]byte, error) { return readBody(r) })
	if err != nil {
		return err
	}
	if route.Stream != nil {
		return route.Stream(ctx, w, r)
	}
	out, err := route.Handle(ctx)
	if err != nil {
		return err
	}
	writeJSON(w, 200, out)
	return nil
}

// prepare finds the route and runs every check a request passes before its handler: role, body schema and
// the repository it concerns.
func (h *Hub) prepare(caller *access.Caller, method, path string, query map[string]string, body func() ([]byte, error)) (*Route, *Ctx, error) {
	route, params := h.match(method, path)
	if route == nil {
		return nil, nil, platform.Errorf("not_found", "See the HTTP API in SPEC.md.", "no route %s %s", method, path)
	}
	for k, v := range params {
		query[k] = v
	}
	ctx := &Ctx{Hub: h, DB: h.DB, Caller: caller, Query: query}
	allowed := false
	for _, role := range route.Roles {
		allowed = allowed || role == caller.Role
	}
	if !allowed {
		return nil, nil, platform.Errorf("forbidden", "This route takes a token with role "+strings.Join(route.Roles, ", ")+".",
			"a %s token cannot call %s %s", caller.Role, route.Method, route.Path)
	}
	if route.Schema != "" {
		raw, err := body()
		if err != nil {
			return nil, nil, err
		}
		if err := contract.Parse(route.Schema, raw, nil); err != nil {
			return nil, nil, err
		}
		ctx.Body = raw
	}
	repo, err := h.admit(ctx, route.Scope)
	if err != nil {
		return nil, nil, err
	}
	ctx.Repo = repo
	return route, ctx, nil
}

// Invoke runs a JSON route for a caller already authenticated, with the checks a request over HTTP gets. The
// remote MCP endpoint calls the API this way. path is escaped, as on the wire.
func (h *Hub) Invoke(caller *access.Caller, method, path string, query map[string]string, body []byte) (any, error) {
	if query == nil {
		query = map[string]string{}
	}
	route, ctx, err := h.prepare(caller, method, path, query, func() ([]byte, error) {
		return body, sized(int64(len(body)))
	})
	if err != nil {
		return nil, err
	}
	if route.Handle == nil {
		return nil, platform.Errorf("not_found", "See the HTTP API in SPEC.md.", "no route %s %s", method, path)
	}
	return route.Handle(ctx)
}

func sized(n int64) error {
	if n <= 0 || n > MaxBody {
		return platform.Errorf("invalid_input", "Send one JSON object of at most 1 MiB.",
			"the body must be JSON of 1 byte to 1 MiB with a Content-Length")
	}
	return nil
}

func readBody(r *http.Request) ([]byte, error) {
	if err := sized(r.ContentLength); err != nil {
		return nil, err
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, MaxBody))
	if err != nil {
		return nil, platform.Errorf("invalid_input", "Send one JSON object of at most 1 MiB.", "cannot read the body: %v", err)
	}
	return body, nil
}

func (h *Hub) admit(ctx *Ctx, scope Scope) (string, error) {
	var repo, why string
	err := h.DB.Read(func(tx *store.Tx) error {
		var err error
		if why, err = access.Gate(tx, ctx.Caller, access.Network); why != "" || err != nil {
			return err
		}
		switch scope.kind {
		case Network.kind:
			repo = access.Network
		case Own.kind:
			repo = ctx.Caller.Space
		default:
			if repo, err = scope.repo(tx, ctx); err != nil {
				return err
			}
		}
		why, err = access.Gate(tx, ctx.Caller, repo)
		return err
	})
	if err != nil {
		return "", err
	}
	if why != "" {
		if scope.missing != nil {
			if err := scope.missing(ctx); err != nil {
				return "", err
			}
		}
		return "", platform.Errorf("forbidden", "Members call the hub only about repositories they can read.",
			"%s is refused: %s", ctx.Caller.Agent, why)
	}
	return repo, nil
}

func (h *Hub) Listen(addr string) (string, net.Listener, error) {
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		return "", nil, platform.Errorf("invalid_input", "Pick another --port, or stop the process that uses this one.",
			"cannot listen on %s: %v", addr, err)
	}
	return "http://" + ln.Addr().String(), ln, nil
}

func (h *Hub) Serve(ln net.Listener, tickEvery time.Duration) error {
	srv := &http.Server{Handler: h, ReadHeaderTimeout: 10 * time.Second}
	h.srvMu.Lock()
	select {
	case <-h.stop:
		h.srvMu.Unlock()
		ln.Close()
		return nil
	default:
	}
	h.srv = srv
	h.srvMu.Unlock()
	go h.tickLoop(tickEvery)
	err := srv.Serve(ln)
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

func (h *Hub) Close() {
	h.once.Do(func() {
		h.srvMu.Lock()
		defer h.srvMu.Unlock()
		close(h.stop)
		if h.srv != nil {
			h.srv.Close()
		}
	})
}

// Tick runs every component tick once, in order; a failing tick is logged and the rest still run.
func (h *Hub) Tick() {
	for _, t := range h.ticks {
		h.run(t)
	}
}

func (h *Hub) run(t Tick) {
	defer func() {
		if p := recover(); p != nil {
			platform.Log("tick.failed", "tick", t.Name, "error", fmt.Sprint(p), "trace", string(debug.Stack()))
		}
	}()
	if err := t.Run(h.DB); err != nil {
		platform.Log("tick.failed", "tick", t.Name, "error", err.Error())
	}
}

// tickLoop runs each component tick on its own clock, so a slow one (a webhook that does not answer) delays
// only itself.
func (h *Hub) tickLoop(every time.Duration) {
	if every <= 0 {
		return
	}
	for _, t := range h.ticks {
		go func() {
			clock := time.NewTicker(every)
			defer clock.Stop()
			for {
				select {
				case <-h.stop:
					return
				case <-clock.C:
					h.run(t)
				}
			}
		}()
	}
}
