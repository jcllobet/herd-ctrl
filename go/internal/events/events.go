// Package events is the hub's append-only event log. Every change to protocol state appends one event;
// clients and bridges follow the log over SSE from any cursor.
package events

import (
	"encoding/json"
	"fmt"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type Event struct {
	ID     string          `json:"id"`
	Space  string          `json:"space"`
	AtMS   int64           `json:"at_ms"`
	Type   string          `json:"type"`
	Actor  string          `json:"actor"`
	Thread *string         `json:"thread"`
	Data   json.RawMessage `json:"data"`
}

func (e Event) DataMap() map[string]any {
	var m map[string]any
	_ = json.Unmarshal(e.Data, &m)
	return m
}

// Append writes one event in tx. It must match event@1; a mismatch is a bug in the caller, so it fails loudly.
func Append(tx *store.Tx, space, typ, actor, thread string, data any) (Event, error) {
	raw, err := json.Marshal(data)
	if err != nil {
		return Event{}, err
	}
	var last string
	if err := tx.QueryRow(`SELECT coalesce(max(id), '') FROM events`).Scan(&last); err != nil {
		return Event{}, err
	}
	e := Event{ID: platform.NewID("", last), Space: space, AtMS: platform.NowMS(), Type: typ, Actor: actor, Data: raw}
	if thread != "" {
		e.Thread = &thread
	}
	whole, _ := json.Marshal(e)
	v, _ := contract.Decode(whole)
	if err := contract.Check("event@1", v); err != nil {
		return Event{}, fmt.Errorf("event does not match event@1: %w", err)
	}
	if _, err := tx.Exec(`INSERT INTO events(id, space, at_ms, type, actor, thread, data) VALUES (?, ?, ?, ?, ?, ?, ?)`,
		e.ID, e.Space, e.AtMS, e.Type, e.Actor, e.Thread, string(raw)); err != nil {
		return Event{}, err
	}
	db := tx.DB
	tx.AfterCommit(db.Changed.Publish)
	return e, nil
}

const Batch = 500

func After(tx *store.Tx, space, cursor string) ([]Event, error) {
	q, args := `SELECT id, space, at_ms, type, actor, thread, data FROM events WHERE id > ? ORDER BY id LIMIT ?`,
		[]any{cursor, Batch}
	if space != "" {
		q, args = `SELECT id, space, at_ms, type, actor, thread, data FROM events WHERE space = ? AND id > ? ORDER BY id LIMIT ?`,
			[]any{space, cursor, Batch}
	}
	rows, err := tx.Query(q, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Event
	for rows.Next() {
		var e Event
		var data string
		if err := rows.Scan(&e.ID, &e.Space, &e.AtMS, &e.Type, &e.Actor, &e.Thread, &data); err != nil {
			return nil, err
		}
		e.Data = json.RawMessage(data)
		out = append(out, e)
	}
	return out, rows.Err()
}
