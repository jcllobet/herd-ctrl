// Package tasks is the hub component for tasks, work records and suggestions. Only the hub moves a task, on
// the task chart; it holds each task's claim token, epoch and lease, and keeps every work record whole.
package tasks

import (
	"cmp"
	"crypto/hmac"
	"crypto/rand"
	"database/sql"
	"encoding/base64"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	columns  = "id, space, title, text, state, controller, claim_hash, epoch, lease_until_ms, slice_ends_ms, paused_by, paused_reason, resets_at_ms, park_deadline_ms, question, record_seq, snapshot_commit, snapshot_ref, snapshot_taken_ms, result, origin, hops, created_ms, updated_ms"
	taskText = "Task %s is ready in %s: %s. Claim it with pastor_task(action=\"claim\", task=\"%s\")."
)

var (
	task      = chart.Load("task")
	ready     = task.Initial
	suggested = chart.Load("suggestion").Initial
	running   = map[string]bool{"working": true, "checkin": true}
	stopped   = map[string]bool{"paused": true, "offered": true}
	unplanned = map[string]bool{suggested: true, "declined": true, "canceled": true}
	pauseCols = []string{"paused_by", "paused_reason", "resets_at_ms", "park_deadline_ms"}
	eventType = map[string]string{"CLAIM": "task.claimed", "SLICE_END": "task.slice_ended", "CHECKIN": "task.checkin",
		"COMPLETE": "task.completed", "ASK_HUMAN": "task.blocked", "ANSWERED": "task.ready", "PAUSE": "task.paused",
		"LEASE_LAPSED": "task.paused", "MEMBER_REMOVED": "task.paused", "ACCESS_LOST": "task.paused",
		"RESUME": "task.resumed", "PARK_DEADLINE": "task.ready", "ACCEPT": "task.ready", "DECLINE": "suggestion.updated",
		"WITHDRAW": "suggestion.updated", "RESUBMIT": "suggestion.updated", "OFFER": "task.offered", "VETO": "task.paused",
		"OFFER_EXPIRED": "task.paused", "CLAIM_HANDOFF": "task.claimed", "CANCEL": "task.canceled"}
)

type Task struct {
	ID, Space, Title, Text, State                         string
	Controller, ClaimHash, PausedBy, PausedReason         *string
	Question, SnapshotCommit, SnapshotRef, Result         *string
	Origin                                                *string
	Epoch, RecordSeq, Hops, CreatedMS, UpdatedMS          int64
	LeaseUntilMS, SliceEndsMS, ResetsAtMS, ParkDeadlineMS *int64
	SnapshotTakenMS                                       *int64
}

func scan(row store.Scanner) (*Task, error) {
	t := &Task{}
	err := row.Scan(&t.ID, &t.Space, &t.Title, &t.Text, &t.State, &t.Controller, &t.ClaimHash, &t.Epoch, &t.LeaseUntilMS,
		&t.SliceEndsMS, &t.PausedBy, &t.PausedReason, &t.ResetsAtMS, &t.ParkDeadlineMS, &t.Question, &t.RecordSeq,
		&t.SnapshotCommit, &t.SnapshotRef, &t.SnapshotTakenMS, &t.Result, &t.Origin, &t.Hops, &t.CreatedMS, &t.UpdatedMS)
	return t, err
}

func (t *Task) Running() bool { return running[t.State] }

func (t *Task) Stopped() bool { return stopped[t.State] }

func (t *Task) Final() bool { return task.IsFinal(t.State) }

func (t *Task) Who() string {
	if t.Controller != nil {
		return *t.Controller
	}
	return platform.Deref(t.PausedBy)
}

func (t *Task) Holds(agent, claim string) bool {
	return t.Running() && platform.Deref(t.Controller) == agent && t.ClaimHash != nil &&
		hmac.Equal([]byte(*t.ClaimHash), []byte(platform.SHA256(claim)))
}

func (t *Task) View() map[string]any {
	var paused any
	if t.Stopped() {
		paused = map[string]any{"by": t.PausedBy, "reason": t.PausedReason, "resets_at_ms": t.ResetsAtMS,
			"park_deadline_ms": t.ParkDeadlineMS}
	}
	return map[string]any{"id": t.ID, "space": t.Space, "title": t.Title, "text": t.Text, "state": t.State,
		"controller": t.Controller, "epoch": t.Epoch, "lease_until_ms": t.LeaseUntilMS, "slice_ends_ms": t.SliceEndsMS,
		"record_seq": t.RecordSeq, "snapshot_commit": t.SnapshotCommit, "result": t.Result, "question": t.Question,
		"paused": paused, "handoff": nil}
}

func NoTask(id string) error {
	return platform.Errorf("not_found", "Use a task id from GET /v1/tasks/{id} or task.ready.", "no task %s", id)
}

func Find(tx *store.Tx, id string) (*Task, error) {
	t, err := scan(tx.QueryRow(`SELECT `+columns+` FROM tasks WHERE id = ?`, id))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return t, err
}

func Get(tx *store.Tx, id string) (*Task, error) {
	t, err := Find(tx, id)
	if err == nil && t == nil {
		err = NoTask(id)
	}
	return t, err
}

func Due(tx *store.Tx, where string, args ...any) ([]*Task, error) {
	return tasksWhere(tx, where+` ORDER BY updated_ms, id`, args...)
}

func HeldBy(tx *store.Tx, agent string) ([]*Task, error) {
	return tasksWhere(tx, `controller = ? OR paused_by = ? ORDER BY created_ms, id`, agent, agent)
}

func tasksWhere(tx *store.Tx, where string, args ...any) ([]*Task, error) {
	return store.Rows(tx, scan, `SELECT `+columns+` FROM tasks WHERE `+where, args...)
}

// readable hides a suggestion from agent tokens, as if it did not exist.
func readable(tx *store.Tx, c *access.Caller, id string) (*Task, error) {
	t, err := Get(tx, id)
	if err == nil && c.IsAgent() && (t.State == suggested || t.State == "declined") {
		return nil, NoTask(id)
	}
	return t, err
}

func leaseMS() int64 { return platform.Seconds("PASTOR_TASK_LEASE_S", 300) }
func sliceMS() int64 { return platform.Seconds("PASTOR_SLICE_S", 900) }

// ParkMS is how long a paused task, or one waiting for a person, keeps its parts of files.
func ParkMS() int64 { return platform.Seconds("PASTOR_PARK_S", 7200) }

// The hooks the components above tasks add to in their init, each run inside the transaction:
var (
	// OnMove follows every task move (suggestions, intents and the handoff watcher).
	OnMove []func(tx *store.Tx, before, after *Task, event, actor string) error
	// HandBack says whether a check-in should hand the task back instead (the watcher).
	HandBack []func(tx *store.Tx, t *Task) (bool, error)
	// OnShow adds to what GET /v1/tasks/{id} shows of a task (the watcher's open handoff).
	OnShow []func(tx *store.Tx, t *Task, shown map[string]any) error
)

func init() {
	OnMove = append(OnMove, followed)
	network.OnAccessLost = append(network.OnAccessLost, accessLost)
	delivery.HiddenFromAgents = append(delivery.HiddenFromAgents, hidden)
}

func shown(tx *store.Tx, t *Task) (map[string]any, error) {
	view := t.View()
	for _, f := range OnShow {
		if err := f(tx, t, view); err != nil {
			return nil, err
		}
	}
	return view, nil
}

// Move takes one task chart move, with column changes, and tells every follower.
func Move(tx *store.Tx, t *Task, event, actor string, changes map[string]any) (*Task, error) {
	to, ok := task.Take(t.State, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Read it with GET /v1/tasks/{id} and act on its state.",
			"task %s is %s and cannot take %s", t.ID, t.State, strings.ToLower(strings.ReplaceAll(event, "_", " ")))
	}
	sets := map[string]any{"state": to, "updated_ms": platform.NowMS()}
	for k, v := range changes {
		sets[k] = v
	}
	if _, given := changes["controller"]; !running[to] && !given {
		sets["controller"] = nil
	}
	for _, k := range pauseCols {
		if _, given := changes[k]; !stopped[to] && !given {
			sets[k] = nil
		}
	}
	after, err := scan(tx.Update("tasks", sets, `id = ? AND state = ? AND epoch = ? RETURNING `+columns, t.ID, t.State, t.Epoch))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, platform.Errorf("invalid_state", "Read it and retry.", "task %s changed while %s acted on it", t.ID, actor)
	}
	if err != nil {
		return nil, err
	}
	if !(unplanned[t.State] && unplanned[to]) {
		if _, err := events.Append(tx, after.Space, eventType[event], actor, after.ID, after.View()); err != nil {
			return nil, err
		}
	}
	platform.Log(eventType[event], "task", after.ID, "actor", actor, "state", to)
	for _, f := range OnMove {
		if err := f(tx, t, after, event, actor); err != nil {
			return nil, err
		}
	}
	return after, nil
}

// offer tells every live reader of the repository, but one, that the task is ready to claim.
func offer(tx *store.Tx, t *Task, but string) error {
	known, err := registry.AgentsIn(tx, t.Space)
	if err != nil {
		return err
	}
	var live []string
	for _, k := range known {
		if k.Presence != registry.Offline {
			live = append(live, k.Agent)
		}
	}
	reach, err := network.Reachable(tx, t.Space, access.Hub, live)
	if err != nil {
		return err
	}
	var readers []string
	for _, a := range reach {
		if a != but {
			readers = append(readers, a)
		}
	}
	if len(readers) == 0 {
		return nil
	}
	_, err = delivery.Tell(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: readers, Urgency: "normal",
		Text: fmt.Sprintf(taskText, t.ID, t.Space, t.Title, t.ID), Data: delivery.NoticeData(map[string]any{"notice": "task_ready", "task": t.ID})})
	platform.Log("task.offered", "task", t.ID, "agents", len(readers))
	return err
}

// author is who made a task or suggestion: a reader of its repository, a member who cannot read it, or the hub.
type author struct{ kind, identity string }

func authorOf(tx *store.Tx, space, identity string) (author, error) {
	in, err := access.IsMember(tx, access.OwnerOf(identity))
	if err != nil || !in {
		return author{"outside", identity}, err
	}
	reads, err := access.CanRead(tx, access.OwnerOf(identity), space)
	if err == nil && reads && access.IsAgentID(identity) {
		reads, err = registry.RegisteredIn(tx, identity, space)
	}
	if reads {
		return author{"reader", identity}, err
	}
	return author{"member", identity}, err
}

func firstLine(text, fallback string) string {
	line, _, _ := strings.Cut(strings.TrimSpace(text), "\n")
	return cmp.Or(platform.Truncate(line, 200), fallback)
}

// submit makes a task, ready for a reader's and a suggestion for any other member; an id seen before
// answers the task it made. A task with no title of its own is named by the first line of its text.
func submit(tx *store.Tx, by author, title, text, space, id string) (*Task, error) {
	if known, err := Find(tx, id); known != nil || err != nil {
		return known, err
	}
	title = firstLine(cmp.Or(title, text), "task")
	state := ready
	if by.kind == "member" {
		state = suggested
	}
	if _, err := delivery.IndexThread(tx, space, "task", title, by.identity, id, state == ready); err != nil {
		return nil, err
	}
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO tasks(id, space, title, text, state, created_ms, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?)`,
		id, space, title, text, state, now, now); err != nil {
		return nil, err
	}
	platform.Log("task.indexed", "task", id, "state", state)
	if state == suggested {
		if err := suggest(tx, id, space, "task", by.identity, title, text, nil); err != nil {
			return nil, err
		}
		return Get(tx, id)
	}
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, space, "task.ready", by.identity, id, t.View()); err != nil {
		return nil, err
	}
	return t, offer(tx, t, by.identity)
}

func create(tx *store.Tx, c *access.Caller, title, text, space, clientID string) (map[string]any, error) {
	if space == access.Network {
		return nil, platform.Errorf("invalid_input", "Name the repository's space, or create it from an agent registered there.",
			"$.space: a task belongs to one repository")
	}
	id := platform.NewID("t_")
	if clientID != "" {
		var err error
		if id, err = delivery.DerivedID(tx, "t_", space, c.Agent, clientID); err != nil {
			return nil, err
		}
	}
	t, err := submit(tx, author{"reader", c.Agent}, title, text, space, id)
	if err != nil {
		return nil, err
	}
	return t.View(), nil
}

type freshClaim struct {
	token   string
	changes map[string]any
}

func newClaim(agent string, t *Task) freshClaim {
	var b [32]byte
	rand.Read(b[:])
	token := "tc_" + base64.RawURLEncoding.EncodeToString(b[:])
	now := platform.NowMS()
	return freshClaim{token, map[string]any{"controller": agent, "claim_hash": platform.SHA256(token), "epoch": t.Epoch + 1,
		"lease_until_ms": now + leaseMS(), "slice_ends_ms": now + sliceMS(), "question": nil}}
}

func claimed(tx *store.Tx, t *Task, token string) (map[string]any, error) {
	if _, err := delivery.Join(tx, t.ID, t.Space, platform.Deref(t.Controller), "party", nil); err != nil {
		return nil, err
	}
	return map[string]any{"task": t.View(), "claim": token, "epoch": t.Epoch, "lease_until_ms": t.LeaseUntilMS,
		"slice_ends_ms": t.SliceEndsMS}, nil
}

func claim(tx *store.Tx, c *access.Caller, id string) (map[string]any, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	if t.State != ready {
		code, held := "invalid_state", ""
		if t.Running() {
			code = "task_claimed"
		}
		if t.Controller != nil {
			held = ", held by " + *t.Controller
		}
		return nil, platform.Errorf(code, "Claim a ready task, or wait for this one to be ready again.",
			"task %s is %s%s", id, t.State, held)
	}
	fresh := newClaim(c.Agent, t)
	fresh.changes["origin"], fresh.changes["hops"] = c.Owner, 0
	after, err := Move(tx, t, "CLAIM", c.Agent, fresh.changes)
	if err != nil {
		return nil, err
	}
	return claimed(tx, after, fresh.token)
}

// HandTo gives an offered task to the agent that claims the handoff, with a new claim.
func HandTo(tx *store.Tx, c *access.Caller, t *Task) (map[string]any, error) {
	fresh := newClaim(c.Agent, t)
	fresh.changes["hops"] = t.Hops + 1
	after, err := Move(tx, t, "CLAIM_HANDOFF", c.Agent, fresh.changes)
	if err != nil {
		return nil, err
	}
	return claimed(tx, after, fresh.token)
}

func held(tx *store.Tx, c *access.Caller, id, claim string) (*Task, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	if !t.Holds(c.Agent, claim) {
		return nil, platform.Errorf("claim_lost", "Stop writing to it; read it with GET /v1/tasks/{id} and claim or resume it if you may.",
			"%s holds no live claim on task %s, which is %s", c.Agent, id, t.State)
	}
	return t, nil
}

func renew(tx *store.Tx, c *access.Caller, id, claim string) (map[string]any, error) {
	if _, err := held(tx, c, id, claim); err != nil {
		return nil, err
	}
	now := platform.NowMS()
	if _, err := tx.Exec(`UPDATE tasks SET lease_until_ms = ?, updated_ms = ? WHERE id = ?`, now+leaseMS(), now, id); err != nil {
		return nil, err
	}
	platform.Log("task.renewed", "task", id, "agent", c.Agent)
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	return t.View(), nil
}

type snapshotOf struct {
	Ref       string `json:"ref"`
	Commit    string `json:"commit"`
	TakenAtMS int64  `json:"taken_at_ms"`
}

func keepSnapshot(tx *store.Tx, id string, s *snapshotOf) error {
	_, err := tx.Exec(`UPDATE tasks SET snapshot_commit = ?, snapshot_ref = ?, snapshot_taken_ms = ?, updated_ms = ?
		WHERE id = ? AND coalesce(snapshot_taken_ms, -1) <= ?`, s.Commit, s.Ref, s.TakenAtMS, platform.NowMS(), id, s.TakenAtMS)
	return err
}

func snapshot(tx *store.Tx, c *access.Caller, id, claim string, s *snapshotOf) (map[string]any, error) {
	if _, err := held(tx, c, id, claim); err != nil {
		return nil, err
	}
	if s != nil {
		if err := keepSnapshot(tx, id, s); err != nil {
			return nil, err
		}
		platform.Log("task.snapshot", "task", id, "agent", c.Agent, "commit", s.Commit)
	}
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	return t.View(), nil
}

func stop(tx *store.Tx, t *Task, event, actor, reason string, resetsAtMS *int64) (*Task, error) {
	return Move(tx, t, event, actor, map[string]any{"paused_by": t.Controller, "paused_reason": reason,
		"resets_at_ms": registry.ResetAt(resetsAtMS), "park_deadline_ms": platform.NowMS() + ParkMS()})
}

// resumes says whether the caller may take a stopped task back: the agent that paused it, or another agent
// of the same person whose harness asks Pastor before every edit. The route's scope keeps both in the
// task's repository.
func resumes(tx *store.Tx, c *access.Caller, t *Task) error {
	by := platform.Deref(t.PausedBy)
	if !t.Stopped() || access.OwnerOf(by) != access.OwnerOf(c.Agent) {
		paused := ""
		if by != "" {
			paused = ", paused by " + by
		}
		return platform.Errorf("invalid_state", "An agent of the person whose agent paused a task resumes it.",
			"task %s is %s%s", t.ID, t.State, paused)
	}
	if by == c.Agent {
		return nil
	}
	hooked, err := registry.EditsUnderIntent(tx, c.Agent)
	if err != nil || hooked {
		return err
	}
	return platform.Errorf("forbidden", "Resume it from a session whose hooks ask Pastor before every edit.",
		"%s cannot carry on task %s, which %s paused", c.Agent, t.ID, by)
}

func resume(tx *store.Tx, c *access.Caller, id string) (map[string]any, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	if err := resumes(tx, c, t); err != nil {
		return nil, err
	}
	fresh := newClaim(c.Agent, t)
	after, err := Move(tx, t, "RESUME", c.Agent, fresh.changes)
	if err != nil {
		return nil, err
	}
	return claimed(tx, after, fresh.token)
}

func askOwner(tx *store.Tx, t *Task, agent, question string) error {
	_, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{access.OwnerOf(agent)},
		Text: fmt.Sprintf("%s asks about task %s: %s", agent, t.ID, question),
		Data: delivery.NoticeData(map[string]any{"notice": "task_question", "task": t.ID})})
	return err
}

func ask(tx *store.Tx, c *access.Caller, id, claim, question string) (map[string]any, error) {
	t, err := held(tx, c, id, claim)
	if err != nil {
		return nil, err
	}
	after, err := Move(tx, t, "ASK_HUMAN", c.Agent, map[string]any{"question": question})
	if err != nil {
		return nil, err
	}
	return map[string]any{"task": after.View()}, askOwner(tx, after, c.Agent, question)
}

// askLanded answers a question sent again after the first one blocked the task, as the first answer did.
func askLanded(tx *store.Tx, c *access.Caller, id, question string) (map[string]any, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	var last string
	err = tx.QueryRow(`SELECT actor FROM events WHERE thread = ? AND type IN ('task.claimed', 'task.resumed')
		ORDER BY id DESC LIMIT 1`, id).Scan(&last)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil || t.State != "blocked" || platform.Truncate(platform.Deref(t.Question), 1000) != platform.Truncate(question, 1000) || last != c.Agent {
		return nil, err
	}
	return map[string]any{"task": t.View()}, nil
}

func answer(tx *store.Tx, c *access.Caller, id, text string) (map[string]any, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	mid, err := delivery.DerivedID(tx, "m_", id, "answer", strconv.FormatInt(t.Epoch, 10), c.Owner)
	if err != nil {
		return nil, err
	}
	var one int
	if tx.QueryRow(`SELECT 1 FROM messages WHERE id = ?`, mid).Scan(&one) == nil {
		return map[string]any{"task": t.View()}, nil
	}
	if t.State != "blocked" {
		return nil, platform.Errorf("invalid_state", "Answer a task that asked a question.",
			"task %s is %s, not waiting for a person", id, t.State)
	}
	in, err := delivery.Participants(tx, id)
	if err != nil {
		return nil, err
	}
	var parties []string
	for _, p := range in {
		if p.Agent != c.Owner {
			parties = append(parties, p.Agent)
		}
	}
	to, err := network.Reachable(tx, t.Space, c.Owner, parties)
	if err != nil {
		return nil, err
	}
	m := &delivery.Message{ID: mid, Space: t.Space, Thread: id, From: c.Owner, To: []delivery.Address{{Kind: "thread", ID: id}},
		Act: "answer", Text: text, Urgency: "normal"}
	if err := delivery.Compose(tx, m); err != nil {
		return nil, err
	}
	if _, err := delivery.Post(tx, m, to); err != nil {
		return nil, err
	}
	after, err := Move(tx, t, "ANSWERED", c.Owner, nil)
	if err != nil {
		return nil, err
	}
	return map[string]any{"task": after.View()}, offer(tx, after, "")
}

func identity(c *access.Caller) string {
	if c.IsAgent() {
		return c.Agent
	}
	return c.Owner
}

// cancel is a reader calling a task off; whoever held it is told its claim ended.
func cancel(tx *store.Tx, c *access.Caller, id, reason string) (map[string]any, error) {
	t, err := readable(tx, c, id)
	if err != nil {
		return nil, err
	}
	if t.State == "canceled" {
		return t.View(), nil
	}
	who := identity(c)
	told := t.Who()
	after, err := Move(tx, t, "CANCEL", who, map[string]any{"result": reason})
	if err != nil {
		return nil, err
	}
	if told != "" && told != who {
		if _, err := delivery.Notify(tx, delivery.Notice{Thread: id, Space: t.Space, To: []string{told},
			Text: fmt.Sprintf("Task %s was canceled by %s (%s). Your claim on it ended; its work records stay in the thread.",
				id, who, reason),
			Data: delivery.NoticeData(map[string]any{"notice": "claim_ended", "task": id})}); err != nil {
			return nil, err
		}
	}
	return after.View(), nil
}

// StopByHub pauses a running task with a work record the hub writes itself, naming the newest snapshot.
func StopByHub(tx *store.Tx, t *Task, event, reason string) (*Task, error) {
	rec, err := hubRecord(t, reason)
	if err != nil {
		return nil, err
	}
	if err := delivery.HubIdentity(tx); err != nil {
		return nil, err
	}
	if _, err := postRecord(tx, t, rec, access.Hub); err != nil {
		return nil, err
	}
	if t, err = Get(tx, t.ID); err != nil {
		return nil, err
	}
	return stop(tx, t, event, access.Hub, reason, nil)
}

func accessLost(tx *store.Tx, login string) error {
	member, err := access.IsMember(tx, login)
	if err != nil {
		return err
	}
	event := "MEMBER_REMOVED"
	if member {
		event = "ACCESS_LOST"
	}
	held, err := Due(tx, `state IN ('working', 'checkin') AND controller IN (SELECT id FROM agents WHERE owner = ?)`, login)
	if err != nil {
		return err
	}
	for _, t := range held {
		reads, err := access.CanRead(tx, login, t.Space)
		if err != nil {
			return err
		}
		if !reads {
			if _, err := StopByHub(tx, t, event, strings.ToLower(event)); err != nil {
				return err
			}
		}
	}
	return nil
}

func lapse(tx *store.Tx, t *Task) error {
	_, err := StopByHub(tx, t, "LEASE_LAPSED", "lease_lapsed")
	return err
}

func endSlice(tx *store.Tx, t *Task) error {
	if _, err := Move(tx, t, "SLICE_END", access.Hub, nil); err != nil {
		return err
	}
	_, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{platform.Deref(t.Controller)},
		Text: fmt.Sprintf("Your slice on task %s is used up. Check in with a work record: continue or complete.", t.ID),
		Data: delivery.NoticeData(map[string]any{"notice": "slice_used_up", "task": t.ID})})
	return err
}

func park(tx *store.Tx, t *Task) error {
	owner := access.OwnerOf(platform.Deref(t.PausedBy))
	if _, err := Move(tx, t, "PARK_DEADLINE", access.Hub, map[string]any{"controller": nil}); err != nil {
		return err
	}
	if member, err := access.IsMember(tx, owner); err != nil || !member {
		return err
	}
	_, err := delivery.Notify(tx, delivery.Notice{Thread: t.ID, Space: t.Space, To: []string{owner}, Urgency: "normal",
		Text: fmt.Sprintf("Task %s sat paused past its park deadline and is ready again for any agent. The parts of files "+
			"it held are free for other tasks; its work records stay in the thread.", t.ID)})
	return err
}

var watchRules = []struct {
	where string
	act   func(tx *store.Tx, t *Task) error
}{
	{"state IN ('working', 'checkin') AND lease_until_ms <= ?", lapse},
	{"state = 'working' AND slice_ends_ms <= ?", endSlice},
	{"state = 'paused' AND park_deadline_ms <= ?", park},
}

// watch pauses tasks whose lease lapsed, ends used-up slices and puts tasks parked too long back to ready.
func watch(db *store.DB) error {
	now := platform.NowMS()
	for _, rule := range watchRules {
		if err := EachDue(db, "watcher.act_failed", rule.where, rule.act, now); err != nil {
			return err
		}
	}
	return nil
}

// EachDue acts on each task where matches, each in its own transaction that checks it still matches, so one
// that fails is logged as failed and leaves the others moving.
func EachDue(db *store.DB, failed, where string, act func(tx *store.Tx, t *Task) error, args ...any) error {
	var ids []string
	if err := db.Read(func(tx *store.Tx) (err error) {
		ids, err = tx.Strings(`SELECT id FROM tasks WHERE `+where+` ORDER BY updated_ms, id`, args...)
		return
	}); err != nil {
		return err
	}
	for _, id := range ids {
		err := db.Write(func(tx *store.Tx) error {
			found, err := Due(tx, "id = ? AND "+where, append([]any{id}, args...)...)
			if err != nil || len(found) == 0 {
				return err
			}
			return act(tx, found[0])
		})
		var pe *platform.Error
		if errors.As(err, &pe) {
			platform.Log(failed, "task", id, "error", pe.Code, "message", pe.Message)
		} else if err != nil {
			return err
		}
	}
	return nil
}

// parked lists the paused tasks of every repository the caller's person reads, soonest park deadline first.
func parked(tx *store.Tx, c *access.Caller) (map[string]any, error) {
	found, err := Due(tx, `state IN ('paused', 'offered')`)
	if err != nil {
		return nil, err
	}
	sort.SliceStable(found, func(i, j int) bool { return *found[i].ParkDeadlineMS < *found[j].ParkDeadlineMS })
	shown := []map[string]any{}
	for _, t := range found {
		if why, err := access.Refusal(tx, t.Space, []string{c.Owner}, 0); err != nil {
			return nil, err
		} else if why == "" {
			shown = append(shown, t.View())
		}
	}
	return map[string]any{"parked": shown}, nil
}
