package daemon

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/guard"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	hubTimeout  = 5 * time.Second
	streamRead  = 45 * time.Second
	maxBackoff  = 10 * time.Second
	notBuiltMS  = 30_000
	maxQueued   = 2000
	jobTries    = 3
	userAgent   = "pastor-daemon/0.1"
	outbox      = "outbox.json"
	sent, retry = "sent", "retry"
	park        = "park"
)

var errHubUnreachable = errors.New("the hub cannot be reached")

// hubTrouble says whether a status means the hub is in trouble, so the call is worth making again: any 5xx but
// 501, which is a route this hub has not built yet.
func hubTrouble(status int) bool { return status >= 500 && status != 501 }

// Refused is the hub refusing to register a session, so nothing can be sent as it.
type Refused struct {
	Status  int
	Payload any
}

func (r *Refused) Error() string { return fmt.Sprintf("hub refused with %d", r.Status) }

var hubHTTP = &http.Client{Transport: &http.Transport{MaxIdleConnsPerHost: 16, IdleConnTimeout: 90 * time.Second},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

// call sends one request to the hub and decodes its JSON answer; GET when body is nil.
func call(base, path string, body any, token string, timeout time.Duration) (int, any, error) {
	method := "GET"
	if body != nil {
		method = "POST"
	}
	return callAs(method, base, path, body, token, timeout)
}

func callAs(method, base, path string, body any, token string, timeout time.Duration) (int, any, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return 0, nil, err
		}
		reader = bytes.NewReader(raw)
	}
	r, err := http.NewRequestWithContext(ctx, method, base+path, reader)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: %v", errHubUnreachable, err)
	}
	if body != nil {
		r.Header.Set("Content-Type", "application/json")
	}
	r.Header.Set("User-Agent", userAgent)
	r.Header.Set("Authorization", "Bearer "+token)
	resp, err := hubHTTP.Do(r)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: %v", errHubUnreachable, err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: %v", errHubUnreachable, err)
	}
	var payload any
	if len(raw) > 0 && json.Unmarshal(raw, &payload) != nil {
		if resp.StatusCode < 400 {
			return 0, nil, fmt.Errorf("%w: the answer is not JSON", errHubUnreachable)
		}
		payload = nil
	}
	return resp.StatusCode, payload, nil
}

// spaceOf is the space a folder's git origin names, such as github.com/acme/payments, or local/<name> for an
// origin that is a path.
func spaceOf(cwd string) string {
	if cwd == "" {
		return ""
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "git", "-C", cwd, "remote", "get-url", "origin").Output()
	remote := strings.TrimSpace(string(out))
	if err != nil || remote == "" {
		return ""
	}
	if space := normalizeRemote(remote); space != "" {
		return space
	}
	name := filepath.Base(strings.TrimRight(remote, "/"))
	return "local/" + strings.TrimSuffix(name, ".git")
}

type job struct {
	Session string `json:"session"`
	Card    M      `json:"card"`
	Path    string `json:"path"`
	Body    any    `json:"body"`
	Keep    bool   `json:"keep"`
	tries   int
}

// Hub is the daemon's link to the hub: calls as a session (registering it on first use), a queue of calls to
// make later in order, and the event stream.
type Hub struct {
	URL        string
	ownerToken string
	state      *State
	fixedSpace string
	registerMu sync.Mutex
	registers  map[string]*sync.Mutex
	saving     sync.Mutex
	mu         sync.Mutex
	wake       chan struct{}
	jobs       []*job
	paused     map[string]int64
	revived    map[string]bool
	reviving   bool
	connected  bool
	parked     int
	Stop       chan struct{}
	stopOnce   sync.Once
}

func newHub(url, ownerToken string, state *State, space string) *Hub {
	h := &Hub{URL: strings.TrimRight(url, "/"), ownerToken: ownerToken, state: state, fixedSpace: space,
		registers: map[string]*sync.Mutex{}, wake: make(chan struct{}, 1), paused: map[string]int64{},
		Stop: make(chan struct{})}
	var saved []*job
	state.store.Load(outbox, &saved)
	h.jobs = saved
	return h
}

func (h *Hub) stop() { h.stopOnce.Do(func() { close(h.Stop) }) }

func (h *Hub) stopped() bool {
	select {
	case <-h.Stop:
		return true
	default:
		return false
	}
}

func (h *Hub) Connected() bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.connected
}

func (h *Hub) spaceAt(folder string) string {
	if h.fixedSpace != "" {
		return h.fixedSpace
	}
	if space := spaceOf(folder); space != "" {
		return space
	}
	name := filepath.Base(strings.TrimRight(folder, "/"))
	if name == "" || name == "/" || name == "." {
		name = "unknown"
	}
	return "local/" + name
}

// place gives a session its space and its work tree's top folder, once.
func (h *Hub) place(s *Session) {
	h.state.mu.Lock()
	placed, cwd := s.Space != "", s.Cwd
	h.state.mu.Unlock()
	if placed {
		return
	}
	root := ""
	if cwd != "" {
		if top := toplevel(cwd); top != "" {
			root = guard.Realpath(top)
		}
	}
	folder := root
	if folder == "" {
		folder = cwd
	}
	space := h.spaceAt(folder)
	h.state.mu.Lock()
	if s.Space == "" {
		s.Root, s.Space = root, space
	}
	h.state.mu.Unlock()
}

// registering is the lock one session registers under, so the two git processes and the register call of a new
// session never hold up another session's edit hook.
func (h *Hub) registering(key string) *sync.Mutex {
	h.registerMu.Lock()
	defer h.registerMu.Unlock()
	if h.registers[key] == nil {
		h.registers[key] = &sync.Mutex{}
	}
	return h.registers[key]
}

func (h *Hub) tokenFor(s *Session) (string, error) {
	h.state.mu.Lock()
	token, current := s.Token, s.Token != "" && s.RegisteredSpace == s.Space
	h.state.mu.Unlock()
	if current {
		return token, nil
	}
	once := h.registering(s.Key)
	once.Lock()
	defer once.Unlock()
	h.place(s)
	h.state.mu.Lock()
	token, card := s.Token, s.card()
	current = s.Token != "" && s.RegisteredSpace == s.Space
	h.state.mu.Unlock()
	if current {
		return token, nil
	}
	status, body, err := call(h.URL, "/v1/agents/register", card, h.ownerToken, hubTimeout)
	if err != nil {
		return "", err
	}
	if t := str(obj(body)["token"]); status == 200 && t != "" {
		h.state.mu.Lock()
		s.Token, s.RegisteredSpace = t, s.Space
		h.state.mu.Unlock()
		platform.Log("daemon.registered", "agent", s.Agent, "space", card["space"])
		return t, nil
	}
	if hubTrouble(status) {
		return "", fmt.Errorf("%w: register answered %d", errHubUnreachable, status)
	}
	return "", &Refused{status, body}
}

// CallAs calls the hub as a session, registering it again once when its token is refused.
func (h *Hub) CallAs(s *Session, path string, body any, timeout time.Duration) (int, any, error) {
	if timeout == 0 {
		timeout = hubTimeout
	}
	token, err := h.tokenFor(s)
	if err != nil {
		return 0, nil, err
	}
	status, payload, err := call(h.URL, path, body, token, timeout)
	if err == nil && status == 401 {
		h.state.mu.Lock()
		s.Token = ""
		h.state.mu.Unlock()
		if token, err = h.tokenFor(s); err != nil {
			return 0, nil, err
		}
		status, payload, err = call(h.URL, path, body, token, timeout)
	}
	return status, payload, err
}

// AsOwner calls the hub with the owner's own token rather than a session's, for what a person asks of it
// through the CLI: their sharing terms and their suggestions. With no method it is a GET for no body and a POST
// for one, as the hub's own routes are.
func (h *Hub) AsOwner(method, path string, body any) (int, any, error) {
	if method == "" {
		return call(h.URL, path, body, h.ownerToken, hubTimeout)
	}
	return callAs(method, h.URL, path, body, h.ownerToken, hubTimeout)
}

// Answer is CallAs with a refusal read as the status it carries, for a caller that only wants to know what the
// hub said. An unreachable hub is still an error.
func (h *Hub) Answer(s *Session, path string, body any, timeout time.Duration) (int, any, error) {
	status, payload, err := h.CallAs(s, path, body, timeout)
	var refused *Refused
	if errors.As(err, &refused) {
		return refused.Status, refused.Payload, nil
	}
	return status, payload, err
}

// Later queues a call to make in order once the hub answers. A kept call survives a restart; an unkept one is
// dropped first when the queue is full, and while its route answers 501.
func (h *Hub) Later(s *Session, path string, body any, keep bool) {
	h.state.mu.Lock()
	j := &job{Session: s.Key, Card: s.card(), Path: path, Body: body, Keep: keep}
	h.state.mu.Unlock()
	h.mu.Lock()
	if !keep && h.paused[path] > platform.NowMS() {
		h.mu.Unlock()
		return
	}
	if len(h.jobs) >= maxQueued {
		for i, old := range h.jobs {
			if !old.Keep {
				h.jobs = append(h.jobs[:i], h.jobs[i+1:]...)
				break
			}
		}
	}
	h.jobs = append(h.jobs, j)
	var kept []*job
	if keep {
		kept = h.kept()
	}
	h.mu.Unlock()
	if kept != nil {
		h.write(kept)
	}
	h.poke()
}

func (h *Hub) Pending() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return len(h.jobs)
}

func (h *Hub) Parked() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.parked
}

func (h *Hub) poke() {
	select {
	case h.wake <- struct{}{}:
	default:
	}
}

// kept lists the queued calls that survive a restart; the caller holds h.mu.
func (h *Hub) kept() []*job {
	kept := []*job{}
	for _, j := range h.jobs {
		if j.Keep {
			kept = append(kept, j)
		}
	}
	return kept
}

// write puts the outbox on disk. It is called without h.mu, so a hook never waits behind a file write.
func (h *Hub) write(kept []*job) {
	h.saving.Lock()
	defer h.saving.Unlock()
	if err := h.state.store.Save(outbox, kept); err != nil {
		platform.Log("daemon.outbox_failed", "error", err.Error())
	}
}

// pause waits for a poke, for the daemon to stop, or for d; with no d it waits for one of the first two, since
// only Later and the loop itself add to the queue and both poke.
func (h *Hub) pause(d time.Duration) bool {
	var tick <-chan time.Time
	if d > 0 {
		timer := time.NewTimer(d)
		defer timer.Stop()
		tick = timer.C
	}
	select {
	case <-h.Stop:
		return false
	case <-h.wake:
		return true
	case <-tick:
		return true
	}
}

func (h *Hub) runQueue() {
	backoff := 500 * time.Millisecond
	for !h.stopped() {
		h.mu.Lock()
		if len(h.jobs) == 0 {
			h.revived, h.reviving = nil, false
			h.mu.Unlock()
			if !h.pause(0) {
				return
			}
			continue
		}
		j := h.jobs[0]
		h.mu.Unlock()
		outcome := h.send(j)
		if outcome == retry {
			if !h.pause(backoff) {
				return
			}
			backoff = min(backoff*2, maxBackoff)
			continue
		}
		backoff = 500 * time.Millisecond
		h.mu.Lock()
		if len(h.jobs) > 0 && h.jobs[0] == j {
			h.jobs = h.jobs[1:]
		}
		if outcome == park {
			h.parked++
		}
		var kept []*job
		if j.Keep {
			kept = h.kept()
		}
		h.mu.Unlock()
		if kept != nil {
			h.write(kept)
		}
	}
}

func (h *Hub) markRevived(key string) (first bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if !h.reviving || h.revived[key] {
		return false
	}
	h.revived[key] = true
	return true
}

func (h *Hub) outage() {
	h.mu.Lock()
	h.revived, h.reviving = map[string]bool{}, true
	h.mu.Unlock()
}

// send makes one queued call. After an outage each session's first call is preceded by a heartbeat, so the hub
// sees it online before what it queued while the hub was away.
func (h *Hub) send(j *job) string {
	s := h.sessionOf(j)
	if h.markRevived(s.Key) {
		if _, _, err := h.CallAs(s, "/v1/agents/signal", M{"signal": "heartbeat"}, 0); errors.Is(err, errHubUnreachable) {
			h.outage()
			return retry
		}
	}
	status, payload, err := h.CallAs(s, j.Path, j.Body, 0)
	var refused *Refused
	switch {
	case errors.Is(err, errHubUnreachable):
		h.outage()
		return retry
	case errors.As(err, &refused):
		platform.Log("daemon.dropped", "path", "/v1/agents/register", "status", refused.Status, "agent", s.Agent,
			"error", errorCode(refused.Payload))
		return sent
	case err != nil:
		platform.Log("daemon.dropped", "path", j.Path, "agent", s.Agent, "error", err.Error())
		return sent
	case status < 300:
		return sent
	case hubTrouble(status):
		h.outage()
		if !h.healthy() {
			return retry
		}
		j.tries++
		if j.tries < jobTries {
			return retry
		}
		platform.Log("daemon.parked", "path", j.Path, "status", status, "agent", s.Agent, "tries", j.tries,
			"error", errorCode(payload))
		return park
	}
	if status == 501 {
		h.mu.Lock()
		h.paused[j.Path] = platform.NowMS() + notBuiltMS
		h.mu.Unlock()
	}
	platform.Log("daemon.dropped", "path", j.Path, "status", status, "agent", s.Agent, "error", errorCode(payload))
	return sent
}

func (h *Hub) healthy() bool {
	status, _, err := call(h.URL, "/v1/network", nil, h.ownerToken, hubTimeout)
	return err == nil && status < 300
}

func (h *Hub) sessionOf(j *job) *Session {
	h.state.mu.Lock()
	defer h.state.mu.Unlock()
	if s := h.state.sessions[j.Session]; s != nil {
		return s
	}
	agent, _ := j.Card["agent"].(string)
	_, sid, _ := strings.Cut(j.Session, ":")
	s := &Session{Key: j.Session, Agent: agent, Owner: str(j.Card["owner"]), Harness: str(j.Card["harness"]),
		SessionID: sid, Space: str(j.Card["space"]), Activity: "offline", Announced: true, PPIDs: map[int]bool{},
		Claims: h.state.claimsOf(agent)}
	h.state.sessions[j.Session] = s
	return s
}

func errorCode(payload any) any {
	if m := obj(payload); m != nil {
		return m["error"]
	}
	return nil
}

func (h *Hub) setConnected(on bool) {
	h.mu.Lock()
	h.connected = on
	h.mu.Unlock()
}

// stream follows the hub's event stream as the owner, resuming from the last event id the daemon handled, and
// reconnects with backoff until the daemon stops.
func (h *Hub) stream(onEvent func(M)) {
	backoff := 500 * time.Millisecond
	for !h.stopped() {
		if err := h.follow(onEvent, &backoff); err != nil {
			platform.Log("daemon.stream", "stream", "disconnected", "error", trim(err.Error(), 200))
		}
		h.setConnected(false)
		timer := time.NewTimer(backoff)
		select {
		case <-h.Stop:
			timer.Stop()
			return
		case <-timer.C:
		}
		backoff = min(backoff*2, maxBackoff)
	}
}

func (h *Hub) follow(onEvent func(M), backoff *time.Duration) error {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() {
		select {
		case <-h.Stop:
			cancel()
		case <-ctx.Done():
		}
	}()
	r, err := http.NewRequestWithContext(ctx, "GET", h.URL+"/v1/events", nil)
	if err != nil {
		return err
	}
	r.Header.Set("Accept", "text/event-stream")
	r.Header.Set("User-Agent", userAgent)
	r.Header.Set("Authorization", "Bearer "+h.ownerToken)
	if cursor := h.state.Cursor(); cursor != "" {
		r.Header.Set("Last-Event-ID", cursor)
	}
	idle := time.AfterFunc(streamRead, cancel)
	defer idle.Stop()
	resp, err := hubHTTP.Do(r)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("the stream answered %d", resp.StatusCode)
	}
	h.setConnected(true)
	*backoff = 500 * time.Millisecond
	platform.Log("daemon.stream", "stream", "connected")
	h.poke()
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 1<<16), 1<<24)
	data := ""
	for sc.Scan() {
		idle.Reset(streamRead)
		line := strings.TrimRight(sc.Text(), "\r")
		switch {
		case strings.HasPrefix(line, "data: "):
			data = line[6:]
		case line == "" && data != "":
			var event M
			if err := json.Unmarshal([]byte(data), &event); err != nil {
				return err
			}
			data = ""
			h.handle(onEvent, event)
			if h.stopped() {
				return nil
			}
		}
	}
	if err := sc.Err(); err != nil {
		return err
	}
	return errors.New("the hub closed the stream")
}

func (h *Hub) handle(onEvent func(M), event M) {
	defer func() {
		if p := recover(); p != nil {
			platform.Log("daemon.event_failed", "id", event["id"], "type", event["type"], "error", fmt.Sprint(p))
		}
	}()
	onEvent(event)
}

func trim(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}
