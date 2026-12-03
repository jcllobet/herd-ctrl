package daemon

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	// baselineFile holds each claim's checkout as it was at the claim: up to 100 000 names and as many blob
	// hashes each, written only when a claim comes or goes, so the 200 ms flush marshals a small state.json.
	baselineFile = "baselines.json"
	liveMS       = 30 * 60 * 1000
	scanCap      = 1024 * 1024
	wakesAhead   = 512
)

var (
	sessionID  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
	openPhases = map[string]bool{"open": true, "context": true, "resolving": true, "escalated": true}
	phaseAfter = map[string]string{"decision.made": "agreed", "decision.vetoed": "vetoed",
		"decision.closed": "closed", "decision.timed_out": "timed_out"}
	errNoSession = errors.New("the hook input has no session_id Pastor can use")
)

// Waiter is a parked Stop hook (a Claude rewake or a Codex linger) waiting for a message for its session.
type Waiter struct {
	key      string
	gone     <-chan struct{}
	released bool
}

// Store keeps the daemon's JSON files in PASTOR_HOME, each replaced whole.
type Store struct{ home string }

// Load reads one of the daemon's files. A file that is there but does not parse is said out loud: everything it
// held, such as the sessions, their claims or the inbox, is gone, and the daemon carries on without it.
func (st *Store) Load(name string, into any) bool {
	raw, err := os.ReadFile(filepath.Join(st.home, name))
	if err != nil {
		if !errors.Is(err, os.ErrNotExist) {
			platform.Log("daemon.state_unreadable", "file", name, "error", err.Error())
		}
		return false
	}
	if err := json.Unmarshal(raw, into); err != nil {
		platform.Log("daemon.state_unreadable", "file", name, "error", err.Error())
		return false
	}
	return true
}

func (st *Store) Save(name string, value any) error {
	raw, err := json.Marshal(value)
	if err != nil {
		return err
	}
	return platform.WriteFile(filepath.Join(st.home, name), raw, 0o600)
}

type savedState struct {
	Cursor    string                       `json:"cursor,omitempty"`
	Threads   map[string]map[string]string `json:"threads"`
	Decisions map[string]M                 `json:"decisions"`
	Claims    map[string]map[string]*Held  `json:"claims"`
	Sessions  []savedSession               `json:"sessions"`
}

// State is everything the daemon knows about its sessions, their inbox and their claims. One mutex guards it;
// nothing holds it across a call to the hub or to git.
type State struct {
	Owner     string
	mu        sync.Mutex
	signal    chan struct{}
	saving    sync.Mutex
	dirty     bool
	store     *Store
	sessions  map[string]*Session
	waiters   map[string]*Waiter
	cursor    string
	threads   map[string]map[string]string
	decisions map[string]M
	claims    map[string]map[string]*Held
	ahead     map[string]string
	aheadKeys []string
	inbox     map[string]*Entry
	wrote     map[string]*Baseline
	order     []string
	done      map[string]bool
	doneKeys  []string
}

func newState(owner, home string) (*State, error) {
	if err := os.MkdirAll(home, 0o700); err != nil {
		return nil, err
	}
	st := &State{Owner: owner, signal: make(chan struct{}), store: &Store{home}, sessions: map[string]*Session{},
		waiters: map[string]*Waiter{}, threads: map[string]map[string]string{}, decisions: map[string]M{},
		claims: map[string]map[string]*Held{}, ahead: map[string]string{}, inbox: map[string]*Entry{}, done: map[string]bool{}}
	var saved savedState
	st.store.Load("state.json", &saved)
	st.cursor = saved.Cursor
	if saved.Threads != nil {
		st.threads = saved.Threads
	}
	if saved.Decisions != nil {
		st.decisions = saved.Decisions
	}
	if saved.Claims != nil {
		st.claims = saved.Claims
	}
	st.store.Load(baselineFile, &st.wrote)
	for agent, held := range st.claims {
		for task, h := range held {
			h.Baseline = st.wrote[agent+"|"+task]
		}
	}
	for _, item := range saved.Sessions {
		if item.Harness == "" {
			continue
		}
		s := &Session{Key: item.Key, Agent: item.Agent, Owner: owner, Harness: item.Harness, SessionID: item.SessionID,
			Cwd: item.Cwd, Transcript: item.Transcript, Offset: size(item.Transcript), Activity: item.Activity,
			SeenMS: item.SeenMS, PPIDs: map[int]bool{}, Space: item.Space, Root: item.Root,
			Claims: st.claimsOf(item.Agent), Takeover: item.Takeover}
		for _, p := range item.PPIDs {
			s.PPIDs[p] = true
		}
		st.sessions[s.Key] = s
	}
	var entries []Entry
	st.store.Load("inbox.json", &entries)
	for _, e := range entries {
		key := e.Key
		if key == "" {
			key = entryKey(e.ID(), e.Recipient)
		}
		st.put(key, &e)
	}
	return st, nil
}

func (st *State) claimsOf(agent string) map[string]*Held {
	if st.claims[agent] == nil {
		st.claims[agent] = map[string]*Held{}
	}
	return st.claims[agent]
}

func entryKey(message, recipient string) string { return message + "|" + recipient }

func (st *State) put(key string, e *Entry) {
	if _, ok := st.inbox[key]; !ok {
		st.order = append(st.order, key)
	}
	e.Key = key
	st.inbox[key] = e
}

func (st *State) entries() []*Entry {
	out := make([]*Entry, 0, len(st.order))
	for _, k := range st.order {
		out = append(out, st.inbox[k])
	}
	return out
}

// copies hands the inbox out by value, so a reader outside the lock never sees an entry being written.
func copies(entries []*Entry) []Entry {
	out := make([]Entry, len(entries))
	for i, e := range entries {
		out[i] = *e
	}
	return out
}

func (st *State) changed() {
	st.dirty = true
	close(st.signal)
	st.signal = make(chan struct{})
}

func (st *State) Session(harness string, id adapters.Identity, ppid int) (*Session, error) {
	if !sessionID.MatchString(id.SessionID) {
		return nil, errNoSession
	}
	key := harness + ":" + id.SessionID
	st.mu.Lock()
	defer st.mu.Unlock()
	s := st.sessions[key]
	if s == nil {
		for _, t := range st.sessions {
			if t.Takeover != "" && t.SessionID == id.SessionID && t.Harness == harness {
				s = t
			}
		}
	}
	if s == nil {
		agent := AgentID(st.Owner, harness, id.SessionID)
		s = &Session{Key: key, Agent: agent, Owner: st.Owner, Harness: harness, SessionID: id.SessionID,
			Activity: "offline", Announced: true, PPIDs: map[int]bool{}, Claims: st.claimsOf(agent)}
		st.sessions[key] = s
		st.dirty = true
	}
	if id.Cwd != "" && s.Takeover == "" {
		s.Cwd = id.Cwd
	}
	if id.Transcript != "" && id.Transcript != s.Transcript {
		s.Transcript, s.Offset, s.Tail = id.Transcript, size(id.Transcript), nil
	}
	if ppid > 0 && len(s.PPIDs) < 16 {
		s.PPIDs[ppid] = true
	}
	s.SeenMS = platform.NowMS()
	return s, nil
}

// Terminal is the session of the person at a terminal, for pastor send.
func (st *State) Terminal(cwd string) *Session {
	st.mu.Lock()
	defer st.mu.Unlock()
	s := st.sessions["cli"]
	if s == nil {
		agent := st.Owner + "/cli"
		s = &Session{Key: "cli", Agent: agent, Owner: st.Owner, Announced: true, PPIDs: map[int]bool{},
			Claims: st.claimsOf(agent)}
		st.sessions["cli"] = s
	}
	s.Cwd, s.SeenMS, s.Activity = cwd, platform.NowMS(), "idle"
	return s
}

func (st *State) Step(s *Session, event string) []string {
	st.mu.Lock()
	defer st.mu.Unlock()
	from := s.Activity
	if !s.Announced {
		from = "offline"
	}
	var signals []string
	s.Activity, s.Tools, signals = presenceStep(from, s.Tools, event)
	s.Announced = true
	if event == "end" {
		st.release(s.Key)
	}
	st.changed()
	return signals
}

func (st *State) live(harness string) []*Session {
	cutoff := platform.NowMS() - liveMS
	var out []*Session
	for _, s := range st.sessions {
		if s.Harness != "" && s.Activity != "offline" && s.SeenMS >= cutoff && (harness == "" || s.Harness == harness) {
			out = append(out, s)
		}
	}
	return out
}

func (st *State) Live(harness string) []*Session {
	st.mu.Lock()
	defer st.mu.Unlock()
	return st.live(harness)
}

func (st *State) alive(s *Session) bool {
	if s.Activity == "offline" {
		return false
	}
	if len(s.PPIDs) > 0 {
		for pid := range s.PPIDs {
			if running(pid) {
				return true
			}
		}
		return false
	}
	return s.SeenMS >= platform.NowMS()-liveMS
}

// Alive says whether a session can still take a turn: its hooks' parent process runs, or it was seen lately.
func (st *State) Alive(s *Session) bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	return st.alive(s)
}

func (st *State) beating() []*Session {
	st.mu.Lock()
	defer st.mu.Unlock()
	var out []*Session
	for _, s := range st.sessions {
		if s.Harness != "" && (s.Takeover != "" || st.alive(s)) {
			out = append(out, s)
		}
	}
	return out
}

func (st *State) announce() []*Session {
	st.mu.Lock()
	defer st.mu.Unlock()
	var out []*Session
	for _, s := range st.sessions {
		if s.Harness != "" && !s.Announced && (s.Takeover != "" || st.alive(s)) {
			s.Announced = true
			out = append(out, s)
		}
	}
	return out
}

func (st *State) withClaims() []*Session {
	st.mu.Lock()
	defer st.mu.Unlock()
	var out []*Session
	for _, s := range st.sessions {
		if s.Harness != "" && len(s.Claims) > 0 {
			out = append(out, s)
		}
	}
	return out
}

func (st *State) Tell(s *Session, id, task, text string, notBeforeMS int64, wake, handoff string) {
	message := M{"id": id, "from": hubSender, "thread": task, "act": "system", "urgency": "interrupt", "text": text,
		"local": true, "task": task, "not_before_ms": notBeforeMS}
	if handoff != "" {
		message["handoff"] = handoff
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	st.put(entryKey(id, s.Agent), &Entry{Message: message, Recipient: s.Agent, Wake: wake})
	st.changed()
}

func (st *State) noteWake(message, agent, wake string) bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	key := entryKey(message, agent)
	e := st.inbox[key]
	if e == nil {
		if _, ok := st.ahead[key]; !ok {
			st.aheadKeys = append(st.aheadKeys, key)
		}
		st.ahead[key] = wake
		for len(st.aheadKeys) > wakesAhead {
			delete(st.ahead, st.aheadKeys[0])
			st.aheadKeys = st.aheadKeys[1:]
		}
		return false
	}
	e.Wake = wake
	st.dirty = true
	return true
}

func (st *State) hasWake(message, agent string) bool {
	st.mu.Lock()
	defer st.mu.Unlock()
	e := st.inbox[entryKey(message, agent)]
	return e != nil && e.Wake != ""
}

// claimed records that the hub granted this entry's wake to its agent, so a delivery that has to be given back
// is not claimed a second time and refused as lost.
func (st *State) claimed(key string) {
	st.mu.Lock()
	defer st.mu.Unlock()
	if e := st.inbox[key]; e != nil {
		e.Claimed = true
		st.dirty = true
	}
}

func (st *State) Drop(entries []Entry) {
	st.mu.Lock()
	defer st.mu.Unlock()
	st.drop(keysOf(entries))
}

// accept queues a streamed message for one of this owner's agents, or for any of the owner's sessions.
func (st *State) accept(message M, recipient string) bool {
	taker := ""
	switch {
	case recipient == st.Owner:
	case strings.HasPrefix(recipient, st.Owner+"/"):
		taker = recipient
	default:
		return false
	}
	key := entryKey(str(message["id"]), taker)
	st.mu.Lock()
	defer st.mu.Unlock()
	if _, ok := st.inbox[key]; ok || st.done[key] {
		return false
	}
	copied := M{}
	for k, v := range message {
		copied[k] = v
	}
	wake := st.ahead[key]
	delete(st.ahead, key)
	st.put(key, &Entry{Message: copied, Recipient: taker, Wake: wake})
	st.changed()
	return true
}

func urgencyOf(m M) string {
	if u := str(m["urgency"]); u != "" {
		return u
	}
	return "normal"
}

func (st *State) due(s *Session, urgencies ...string) []*Entry {
	now := platform.NowMS()
	var out []*Entry
	for _, e := range st.entries() {
		notBefore, _ := num(e.Message["not_before_ms"])
		if !slices.Contains(urgencies, urgencyOf(e.Message)) || !st.fits(s, e) || notBefore > now {
			continue
		}
		if s.Limited && str(e.Message["task"]) == "" {
			continue
		}
		if e.Deliveries == 0 || s.Offset >= size(s.Transcript) && e.due(now) {
			out = append(out, e)
		}
	}
	return out
}

func (st *State) Due(s *Session, urgencies ...string) []Entry {
	st.mu.Lock()
	defer st.mu.Unlock()
	return copies(st.due(s, urgencies...))
}

func (st *State) fits(s *Session, e *Entry) bool {
	if e.Recipient != "" {
		return e.Recipient == s.Agent
	}
	if s.Harness == "" {
		return false
	}
	space := str(e.Message["space"])
	if space == "" || s.Space == space {
		return true
	}
	for _, other := range st.live("") {
		if other != s && other.Space == space {
			return false
		}
	}
	return true
}

func (st *State) Take(s *Session, entries []Entry) string {
	now := platform.NowMS()
	st.mu.Lock()
	defer st.mu.Unlock()
	outstanding := false
	for _, e := range st.inbox {
		if e.Recipient == s.Agent && e.Deliveries > 0 {
			outstanding = true
		}
	}
	if !outstanding {
		s.Offset, s.Tail = size(s.Transcript), nil
	}
	framed := make([]string, 0, len(entries))
	for i := range entries {
		e := st.inbox[entries[i].Key]
		if e == nil {
			continue
		}
		e.Recipient, e.Deliveries, e.LastMS = s.Agent, e.Deliveries+1, now
		entries[i] = *e
		framed = append(framed, frame(e.Message, st.Owner, e.Deliveries > 1))
	}
	st.dirty = true
	return strings.Join(framed, "\n\n")
}

// GiveBack undoes a delivery whose answer never reached the session.
func (st *State) GiveBack(entries []Entry) {
	st.mu.Lock()
	defer st.mu.Unlock()
	for _, taken := range entries {
		if e := st.inbox[taken.Key]; e != nil {
			e.Deliveries = max(0, e.Deliveries-1)
		}
	}
	st.changed()
}

// scan reads the session's transcript since the last scan: a delivered message whose id shows there was read; one
// handed out three times and never seen is spent.
func (st *State) scan(s *Session) (readOnes, spentOnes []Entry) {
	st.mu.Lock()
	var unread []string
	for _, e := range st.entries() {
		if e.Recipient == s.Agent && e.Deliveries > 0 {
			unread = append(unread, e.Key)
		}
	}
	path, offset, tail := s.Transcript, s.Offset, s.Tail
	st.mu.Unlock()
	if len(unread) == 0 {
		return nil, nil
	}
	var data []byte
	if path != "" {
		data = adapters.ReadRegular(path, scanCap, offset, false)
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	seen := append(append([]byte{}, tail...), data...)
	if s.Offset == offset {
		s.Offset = offset + int64(len(data))
		s.Tail = seen[max(0, len(seen)-transcriptTail):]
	}
	caught := s.Offset >= size(path)
	now := platform.NowMS()
	for _, key := range unread {
		e := st.inbox[key]
		switch {
		case e == nil:
		case bytes.Contains(seen, []byte(e.ID())):
			readOnes = append(readOnes, *e)
		case caught && e.spent(now):
			spentOnes = append(spentOnes, *e)
		}
	}
	st.drop(append(keysOf(readOnes), keysOf(spentOnes)...))
	if len(readOnes) > 0 {
		platform.Log("receipt.read", "agent", s.Agent, "messages", ids(readOnes))
	}
	return readOnes, spentOnes
}

func ids(entries []Entry) []string {
	out := make([]string, len(entries))
	for i, e := range entries {
		out[i] = e.ID()
	}
	return out
}

func keysOf(entries []Entry) []string {
	out := make([]string, len(entries))
	for i, e := range entries {
		out[i] = e.Key
	}
	return out
}

// markRead drops the messages a session read some other way, such as through pastor_inbox or a reply.
func (st *State) markRead(s *Session, messages []string) []Entry {
	want := map[string]bool{}
	for _, m := range messages {
		want[m] = true
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	var gone []Entry
	for _, e := range st.entries() {
		if want[e.ID()] && (e.Recipient == s.Agent || e.Recipient == "") {
			gone = append(gone, *e)
		}
	}
	st.drop(keysOf(gone))
	return gone
}

func (st *State) unreadFor(s *Session) []Entry {
	var out []Entry
	for _, e := range st.entries() {
		if e.Recipient == s.Agent || e.Recipient == "" && st.fits(s, e) {
			out = append(out, *e)
		}
	}
	return out
}

func (st *State) drop(keys []string) {
	if len(keys) == 0 {
		return
	}
	gone := map[string]bool{}
	for _, k := range keys {
		gone[k] = true
	}
	kept := st.order[:0:0]
	for _, k := range st.order {
		if gone[k] {
			delete(st.inbox, k)
			st.finished(k)
		} else {
			kept = append(kept, k)
		}
	}
	st.order = kept
	st.dirty = true
}

// finished remembers a message the daemon is done with, so a receipt event the stream repeats for it later does
// not queue it again.
func (st *State) finished(key string) {
	if !st.done[key] {
		st.done[key] = true
		st.doneKeys = append(st.doneKeys, key)
	}
	for len(st.doneKeys) > remembered {
		delete(st.done, st.doneKeys[0])
		st.doneKeys = st.doneKeys[1:]
	}
}

func (st *State) openWaiter(s *Session, gone <-chan struct{}) *Waiter {
	st.mu.Lock()
	defer st.mu.Unlock()
	st.release(s.Key)
	w := &Waiter{key: s.Key, gone: gone}
	st.waiters[s.Key] = w
	return w
}

func (st *State) closeWaiter(w *Waiter) {
	st.mu.Lock()
	defer st.mu.Unlock()
	if st.waiters[w.key] == w {
		delete(st.waiters, w.key)
	}
	w.released = true
}

func (st *State) release(key string) {
	if old := st.waiters[key]; old != nil {
		delete(st.waiters, key)
		old.released = true
		st.changed()
	}
}

func (st *State) waiting(s *Session) bool {
	_, ok := st.waiters[s.Key]
	return ok
}

// wait parks until the idle session has a message, the waiter is released or its client is gone, or deadline.
func (st *State) wait(w *Waiter, s *Session, deadline time.Time) []Entry {
	timer := time.NewTimer(time.Until(deadline))
	defer timer.Stop()
	for {
		st.mu.Lock()
		if w.released || !time.Now().Before(deadline) {
			st.mu.Unlock()
			return nil
		}
		if s.Activity == "idle" {
			if entries := st.due(s, "interrupt", "normal"); len(entries) > 0 {
				out := copies(entries)
				st.mu.Unlock()
				return out
			}
		}
		signal := st.signal
		st.mu.Unlock()
		select {
		case <-signal:
		case <-w.gone:
			return nil
		case <-timer.C:
			return nil
		}
	}
}

func (st *State) noteThread(thread, agent, role string) {
	st.mu.Lock()
	defer st.mu.Unlock()
	members := st.threads[thread]
	if members == nil {
		members = map[string]string{}
		st.threads[thread] = members
	}
	if role == "" {
		delete(members, agent)
	} else {
		members[agent] = role
	}
	st.dirty = true
}

func (st *State) noteDecision(kind string, data M) {
	st.mu.Lock()
	defer st.mu.Unlock()
	if _, phase := data["phase"]; phase && data["id"] != nil {
		kept := M{}
		for _, k := range []string{"id", "thread", "question", "mode", "phase"} {
			kept[k] = data[k]
		}
		st.decisions[str(data["id"])] = kept
	} else if after, ok := phaseAfter[kind]; ok && st.decisions[str(data["decision"])] != nil {
		st.decisions[str(data["decision"])]["phase"] = after
	}
	st.dirty = true
}

func (st *State) KeepClaim(s *Session, task string, held *Held) {
	st.mu.Lock()
	defer st.mu.Unlock()
	if held == nil {
		delete(s.Claims, task)
	} else {
		s.Claims[task] = held
	}
	st.dirty = true
}

func (st *State) setCursor(cursor string) {
	st.mu.Lock()
	defer st.mu.Unlock()
	st.cursor = cursor
	st.dirty = true
}

func (st *State) Cursor() string {
	st.mu.Lock()
	defer st.mu.Unlock()
	return st.cursor
}

func (st *State) Flush() error {
	st.saving.Lock()
	defer st.saving.Unlock()
	st.mu.Lock()
	if !st.dirty {
		st.mu.Unlock()
		return nil
	}
	st.dirty = false
	inbox := make([]Entry, 0, len(st.order))
	for _, k := range st.order {
		inbox = append(inbox, *st.inbox[k])
	}
	claims := map[string]map[string]*Held{}
	baselines := map[string]*Baseline{}
	for agent, held := range st.claims {
		if len(held) > 0 {
			claims[agent] = held
		}
		for task, h := range held {
			if h.Baseline != nil {
				baselines[agent+"|"+task] = h.Baseline
			}
		}
	}
	saved := savedState{Cursor: st.cursor, Threads: st.threads, Decisions: st.decisions, Claims: claims}
	for _, s := range st.sessions {
		if s.Harness != "" {
			saved.Sessions = append(saved.Sessions, s.saved())
		}
	}
	inboxRaw, err1 := json.Marshal(inbox)
	stateRaw, err2 := json.Marshal(saved)
	var baselineRaw []byte
	var err3 error
	if !sameKeys(baselines, st.wrote) {
		baselineRaw, err3 = json.Marshal(baselines)
		st.wrote = baselines
	}
	st.mu.Unlock()
	if err := errors.Join(err1, err2, err3); err != nil {
		return err
	}
	if baselineRaw != nil {
		if err := st.store.Save(baselineFile, json.RawMessage(baselineRaw)); err != nil {
			st.mu.Lock()
			st.wrote, st.dirty = nil, true
			st.mu.Unlock()
			return err
		}
	}
	if err := st.store.Save("inbox.json", json.RawMessage(inboxRaw)); err != nil {
		return err
	}
	return st.store.Save("state.json", json.RawMessage(stateRaw))
}

// sameKeys says whether the two sets of baselines are for the same claims. A claim's baseline is read once,
// when the task is claimed, and never changes, so this says whether the file on disk is still current.
func sameKeys(now, wrote map[string]*Baseline) bool {
	if len(now) != len(wrote) {
		return false
	}
	for key := range now {
		if _, ok := wrote[key]; !ok {
			return false
		}
	}
	return true
}

func running(pid int) bool {
	err := syscall.Kill(pid, 0)
	if errors.Is(err, syscall.ESRCH) {
		return false
	}
	if errors.Is(err, syscall.EPERM) {
		return true
	}
	return pid > 1
}

func size(path string) int64 {
	if path == "" {
		return 0
	}
	info, err := os.Stat(path)
	if err != nil {
		return 0
	}
	return info.Size()
}
