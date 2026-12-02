package mcp

import (
	"encoding/json"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

// status shows the caller's presence, the threads it is in, their open decisions, its unread messages
// (framed, as the local server frames them) and the tasks it holds.
func (s *session) status(args map[string]any) (any, error) {
	c := s.ctx.Caller
	return hub.Read(s.ctx, func(tx *store.Tx) (map[string]any, error) {
		presence, err := registry.PresenceOf(tx, c.Agent)
		if err != nil {
			return nil, err
		}
		threads, open, err := threadsOf(tx, c)
		if err != nil {
			return nil, err
		}
		unread, err := unreadOf(tx, c)
		if err != nil {
			return nil, err
		}
		held, err := tasks.HeldBy(tx, c.Agent)
		if err != nil {
			return nil, err
		}
		shown := []map[string]any{}
		for _, t := range held {
			shown = append(shown, map[string]any{"id": t.ID, "title": t.Title, "state": t.State, "epoch": t.Epoch, "record_seq": t.RecordSeq})
		}
		return map[string]any{"agent": c.Agent, "owner": c.Owner, "space": c.Space, "presence": presence, "hub": "connected",
			"unread": unread, "threads": threads, "decisions": open, "tasks": shown}, nil
	})
}

// threadsOf lists the threads the caller is in, oldest first, and the decisions still open in them.
func threadsOf(tx *store.Tx, c *access.Caller) ([]map[string]any, []map[string]any, error) {
	type in struct{ thread, role string }
	rows, err := store.Rows(tx, func(row store.Scanner) (in, error) {
		var i in
		err := row.Scan(&i.thread, &i.role)
		return i, err
	}, `SELECT p.thread, p.role FROM participants p JOIN threads t ON t.id = p.thread WHERE p.agent = ? AND p.left_ms IS NULL
		AND t.space = ? ORDER BY t.created_ms, t.rowid`, c.Agent, c.Space)
	if err != nil {
		return nil, nil, err
	}
	threads, open := []map[string]any{}, []map[string]any{}
	for _, r := range rows {
		threads = append(threads, map[string]any{"thread": r.thread, "role": r.role})
		d, _, err := delivery.DecisionOf(tx, r.thread, c.Space)
		if err != nil {
			return nil, nil, err
		}
		if phase, _ := d["phase"].(string); openPhases[phase] {
			open = append(open, map[string]any{"id": d["id"], "thread": d["thread"], "question": d["question"], "mode": d["mode"],
				"phase": phase})
		}
	}
	return threads, open, nil
}

// unreadOf lists the messages of the caller's repository not yet read, previewed and framed, in the order sent,
// leaving out any the network no longer lets reach the caller.
func unreadOf(tx *store.Tx, c *access.Caller) ([]map[string]any, error) {
	messages, err := store.Rows(tx, func(row store.Scanner) (*delivery.Message, error) {
		var body string
		if err := row.Scan(&body); err != nil {
			return nil, err
		}
		m := &delivery.Message{}
		return m, json.Unmarshal([]byte(body), m)
	}, `SELECT m.body FROM receipts r JOIN messages m ON m.id = r.message WHERE r.recipient = ? AND r.state IN ('sent', 'delivered')
		AND m.space = ? ORDER BY m.sent_ms, m.rowid`, c.Agent, c.Space)
	if err != nil {
		return nil, err
	}
	unread := []map[string]any{}
	for _, m := range messages {
		if why, err := access.Refusal(tx, c.Space, []string{m.From, c.Agent}, m.SentMS); err != nil {
			return nil, err
		} else if why != "" {
			continue
		}
		preview := *m
		preview.Text = platform.Truncate(m.Text, unreadPreview)
		unread = append(unread, map[string]any{"id": m.ID, "from": m.From, "act": m.Act, "thread": m.Thread,
			"framed": delivery.Frame(&preview, c.Owner, false)})
	}
	return unread, nil
}
