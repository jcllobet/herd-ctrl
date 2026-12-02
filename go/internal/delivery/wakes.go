package delivery

import (
	"database/sql"
	"maps"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	WakeMessage = "message"
	WakeResume  = "resume"
	WakeAsk     = "ask"
	WakeHandoff = "handoff"
	reserveMS   = 60 * 1000
	wakeColumns = `id, agent, space, thread, reason, message, task, ask, handoff, state, deliveries, retry_ms, deadline_ms`
)

var wake = chart.Load("wake")

func redeliverMS() int64 { return platform.Seconds("PASTOR_WAKE_REDELIVER_S", 900) }

type wakeRow struct {
	ID, Agent, Space, Thread, Reason string
	Message, Task, Ask, Handoff      sql.NullString
	State                            string
	Deliveries, RetryMS, DeadlineMS  int64
}

func (w *wakeRow) view() map[string]any {
	return map[string]any{"wake": w.ID, "agent": w.Agent, "space": w.Space, "thread": w.Thread, "reason": w.Reason,
		"message": store.Nullable(w.Message), "task": store.Nullable(w.Task), "ask": store.Nullable(w.Ask),
		"handoff": store.Nullable(w.Handoff), "state": w.State, "deliveries": w.Deliveries, "deadline_ms": w.DeadlineMS}
}

func (w *wakeRow) open(now int64) bool {
	return (w.State == "queued" || w.State == "handed") && now < w.DeadlineMS
}

func scanWake(row store.Scanner) (*wakeRow, error) {
	w := &wakeRow{}
	return w, row.Scan(&w.ID, &w.Agent, &w.Space, &w.Thread, &w.Reason, &w.Message, &w.Task, &w.Ask, &w.Handoff,
		&w.State, &w.Deliveries, &w.RetryMS, &w.DeadlineMS)
}

func scanWakes(tx *store.Tx, where string, args ...any) ([]*wakeRow, error) {
	return store.Rows(tx, scanWake, `SELECT `+wakeColumns+` FROM wakes WHERE `+where, args...)
}

func wakeOf(tx *store.Tx, id, agent string) (*wakeRow, error) {
	found, err := scanWakes(tx, `id = ?`, id)
	if err != nil {
		return nil, err
	}
	if len(found) == 0 || (agent != "" && found[0].Agent != agent) {
		return nil, platform.Errorf("not_found", "Use a wake id from GET /v1/wakes/next or a wake.queued event addressed to this agent.",
			"no wake %s for %s", id, agent)
	}
	return found[0], nil
}

func moveWake(tx *store.Tx, w *wakeRow, event, actor string, changes map[string]any) (*wakeRow, error) {
	state, err := wake.Move(w.State, event)
	if err != nil {
		return nil, err
	}
	sets := map[string]any{"state": state}
	maps.Copy(sets, changes)
	after, err := scanWake(tx.Update("wakes", sets, `id = ? RETURNING `+wakeColumns, w.ID))
	if err != nil {
		return nil, err
	}
	return after, wakeEvent(tx, after, "wake."+state, actor)
}

func wakeEvent(tx *store.Tx, w *wakeRow, typ, actor string) error {
	_, err := events.Append(tx, w.Space, typ, actor, w.Thread, w.view())
	platform.Log(typ, "wake", w.ID, "agent", w.Agent, "reason", w.Reason, "deliveries", w.Deliveries)
	return err
}

// WakeRequest asks the hub to wake a session for one reason; the reason's own id is set.
type WakeRequest struct {
	Agent, Space, Thread, Reason string
	Message, Task, Ask, Handoff  string
	DueMS                        *int64
	DeadlineMS                   int64
}

// QueueWake queues a wake unless one already exists for the same receipt, question, reset or handoff.
func QueueWake(tx *store.Tx, r WakeRequest) (map[string]any, error) {
	now := platform.NowMS()
	id := platform.NewID("w_")
	res, err := tx.Exec(`INSERT OR IGNORE INTO wakes(id, agent, space, thread, reason, message, task, ask, handoff, due_ms,
		state, retry_ms, deadline_ms, created_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		id, r.Agent, r.Space, r.Thread, r.Reason, store.NullIfEmpty(r.Message), store.NullIfEmpty(r.Task), store.NullIfEmpty(r.Ask), store.NullIfEmpty(r.Handoff), r.DueMS,
		wake.Initial, now, r.DeadlineMS, now)
	if err != nil {
		return nil, err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return nil, nil
	}
	w, err := wakeOf(tx, id, "")
	if err != nil {
		return nil, err
	}
	return w.view(), wakeEvent(tx, w, "wake.queued", access.Hub)
}

// nextWake hands out the agent's oldest due wake and holds it back a minute from other askers.
func nextWake(tx *store.Tx, agent string) (map[string]any, error) {
	now := platform.NowMS()
	found, err := scanWakes(tx, `agent = ? AND state = 'queued' AND retry_ms <= ? AND deadline_ms > ? ORDER BY created_ms, id LIMIT 1`,
		agent, now, now)
	if err != nil || len(found) == 0 {
		return nil, err
	}
	if _, err := tx.Exec(`UPDATE wakes SET retry_ms = ? WHERE id = ?`, now+reserveMS, found[0].ID); err != nil {
		return nil, err
	}
	return found[0].view(), nil
}

// ackWake records that the daemon took the wake; unclaimed, it is redelivered later.
func ackWake(tx *store.Tx, c *access.Caller, id string) (*wakeRow, error) {
	w, err := wakeOf(tx, id, c.Agent)
	if err != nil {
		return nil, err
	}
	now := platform.NowMS()
	if !w.open(now) {
		state := w.State
		if state == "queued" || state == "handed" {
			state = "expired"
		}
		return nil, platform.Errorf("invalid_state", "Drop it: it was claimed, or it passed its deadline and its owner was told.",
			"wake %s is %s", id, state)
	}
	return moveWake(tx, w, "HAND_OVER", c.Agent, map[string]any{"deliveries": w.Deliveries + 1, "retry_ms": now + redeliverMS()})
}

// claimWake lets one turn start the work; a wake past its deadline is nil, one already claimed is claim_lost.
func claimWake(tx *store.Tx, c *access.Caller, id string) (*wakeRow, error) {
	w, err := wakeOf(tx, id, c.Agent)
	if err != nil {
		return nil, err
	}
	now := platform.NowMS()
	if w.State == "expired" || ((w.State == "queued" || w.State == "handed") && now >= w.DeadlineMS) {
		platform.Log("wake.claim_refused", "wake", id, "agent", c.Agent, "why", "expired")
		return nil, nil
	}
	if !w.open(now) {
		return nil, platform.Errorf("claim_lost", "Another turn took this wake; start nothing.", "wake %s is already claimed", id)
	}
	return moveWake(tx, w, "CLAIM", c.Agent, map[string]any{"claimed_ms": now})
}

// wakeDelivered claims a message wake once its message reached the session some other way.
func wakeDelivered(tx *store.Tx, message, agent string) error {
	now := platform.NowMS()
	found, err := scanWakes(tx, `message = ? AND agent = ? AND state IN ('queued', 'handed') AND deadline_ms > ?`, message, agent, now)
	if err != nil || len(found) == 0 {
		return err
	}
	_, err = moveWake(tx, found[0], "CLAIM", agent, map[string]any{"claimed_ms": now})
	return err
}

func requeueDue(tx *store.Tx, now int64) error {
	due, err := scanWakes(tx, `state = 'handed' AND retry_ms <= ? AND deadline_ms > ?`, now, now)
	if err != nil {
		return err
	}
	if len(due) > 0 {
		platform.Log("watch.scan", "handed", len(due))
	}
	for _, w := range due {
		if _, err := moveWake(tx, w, "REDELIVER", access.Hub, map[string]any{"retry_ms": now}); err != nil {
			return err
		}
	}
	return nil
}

func expireWakes(tx *store.Tx, now int64) ([]*wakeRow, error) {
	due, err := scanWakes(tx, `state IN ('queued', 'handed') AND deadline_ms <= ?`, now)
	if err != nil {
		return nil, err
	}
	var ended []*wakeRow
	for _, w := range due {
		after, err := moveWake(tx, w, "DEADLINE", access.Hub, nil)
		if err != nil {
			return nil, err
		}
		platform.Log("watch.expired", "wake", after.ID, "agent", after.Agent, "deliveries", after.Deliveries)
		ended = append(ended, after)
	}
	return ended, nil
}

// EndHandoff ends the open wake of a handoff: claimed when the offer was claimed, expired when it ended any
// other way, so a daemon that has not taken it yet starts nothing.
func EndHandoff(tx *store.Tx, handoff string, claimed bool) error {
	found, err := scanWakes(tx, `handoff = ? AND state IN ('queued', 'handed')`, handoff)
	if err != nil || len(found) == 0 {
		return err
	}
	if claimed {
		_, err = moveWake(tx, found[0], "CLAIM", access.Hub, map[string]any{"claimed_ms": platform.NowMS()})
		return err
	}
	_, err = moveWake(tx, found[0], "DEADLINE", access.Hub, nil)
	return err
}
