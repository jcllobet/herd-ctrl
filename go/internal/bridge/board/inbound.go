package board

import (
	"cmp"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

type batch struct {
	events []Event
	cursor string
	done   chan struct{}
}

// follow long-polls the Board's feed and hands each page to Run, waiting until it is handled, so the stored
// cursor is always where the next page starts.
func (b *Bridge) follow(ctx context.Context, out chan<- batch) {
	for ctx.Err() == nil {
		cursor, err := b.cursor("board")
		if err == nil && cursor == "" {
			if cursor, err = b.Board.Head(ctx); err == nil {
				err = b.advance("board", cursor)
			}
		}
		var page []Event
		var next string
		if err == nil {
			page, next, err = b.Board.Events(ctx, cursor, 25*time.Second)
		}
		if err != nil {
			platform.Log("board.retry", "log", "board", "error", err)
			sleep(ctx, 5*time.Second)
			continue
		}
		if next == "" || next == cursor {
			continue
		}
		done := make(chan struct{})
		select {
		case out <- batch{page, next, done}:
			<-done
		case <-ctx.Done():
		}
	}
}

func (b *Bridge) drainBoard(ctx context.Context, got batch) {
	for _, e := range got.events {
		if err := settle(b.in(ctx, e), "board_event", e.Cursor, "type", e.Type); err != nil {
			platform.Log("board.retry", "log", "board", "error", err)
			return
		}
		if err := b.advance("board", e.Cursor); err != nil {
			return
		}
	}
	b.advance("board", got.cursor)
}

// member is the network member a Board person is: their Board handle is their login on the hub. "" for
// anyone else, who can read the Board but not move Pastor's work, and for any profile, the bridge's own
// writes among them.
func (b *Bridge) member(e Event) (string, error) {
	if e.Actor == nil || e.Actor.Kind != "person" {
		return "", nil
	}
	login := strings.ToLower(e.Actor.Handle)
	var member bool
	err := b.db().Read(func(tx *store.Tx) (err error) {
		member, err = access.IsMember(tx, login)
		return err
	})
	if !member || err != nil {
		platform.Log("board.not_a_member", "handle", e.Actor.Handle, "type", e.Type)
		return "", err
	}
	return login, nil
}

// in applies one Board event a member made to the hub.
func (b *Bridge) in(ctx context.Context, e Event) error {
	m := e.Message
	if m == nil {
		return nil
	}
	switch e.Type {
	case "message.posted", "task.created", "task.assigned", "task.canceled":
	default:
		return nil
	}
	if e.Type == "message.posted" { // one already brought in, when the feed is read again
		if hubID, err := b.hubOf(m.ID); hubID != "" || err != nil {
			return err
		}
	}
	login, err := b.member(e)
	if login == "" || err != nil {
		return err
	}
	owner := &access.Caller{Agent: login, Owner: login, Role: "owner"}
	switch e.Type {
	case "message.posted":
		return b.post(m, login, owner)
	case "task.canceled":
		task, err := b.hubOf(m.ID)
		if task == "" || err != nil {
			return err
		}
		reason := "canceled on the Board"
		var p struct{ Reason string }
		if json.Unmarshal(e.Payload, &p) == nil && p.Reason != "" {
			reason += ": " + p.Reason
		}
		_, err = b.invoke(owner, "POST", "/v1/tasks/"+task+"/cancel", map[string]any{"reason": clipTo(reason, 1000)})
		return err
	default: // a card made or assigned for pastor becomes a hub task
		if m.Task == nil || m.Task.For == nil || *m.Task.For != b.me.Principal+"+"+pastor || m.Re != nil {
			return nil
		}
		if task, err := b.hubOf(m.ID); task != "" || err != nil {
			return err
		}
		space, err := b.space(m.Channel)
		if space == "" || err != nil {
			platform.Log("board.unknown_channel", "channel", m.Channel)
			return err
		}
		title, text, _ := strings.Cut(strings.TrimSpace(m.Text), "\n")
		made, err := b.invoke(owner, "POST", "/v1/tasks", map[string]any{"space": space, "id": keyBack + m.ID,
			"title": clipTo(cmp.Or(title, "task from the Board"), 200), "text": clipTo(strings.TrimSpace(text), 4000)})
		if err != nil {
			return err
		}
		var t struct{ ID string }
		json.Unmarshal(made, &t)
		return b.link(t.ID, m.ID)
	}
}

func (b *Bridge) invoke(c *access.Caller, method, path string, body any) (json.RawMessage, error) {
	raw, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	out, err := b.Hub.Invoke(c, method, path, nil, raw)
	if err != nil {
		return nil, err
	}
	return json.Marshal(out)
}

var mention = regexp.MustCompile(`@\[([^\]\s]+)\]`)

// mentioned is each agent in the repository the text names with a Board mention of its profile.
func (b *Bridge) mentioned(text, space string) ([]map[string]string, error) {
	found := mention.FindAllStringSubmatch(text, -1)
	if len(found) == 0 {
		return nil, nil
	}
	var agents []string
	if err := b.db().Read(func(tx *store.Tx) (err error) {
		agents, err = tx.Strings(`SELECT id FROM agents WHERE space = ? AND `+access.AgentRows+` AND revoked_ms IS NULL`, space)
		return err
	}); err != nil {
		return nil, err
	}
	var to []map[string]string
	for _, f := range found {
		principal, profile, _ := strings.Cut(f[1], "+")
		for _, agent := range agents {
			if principal == b.me.Principal && Profile(agent) == profile && !relayed(agent) {
				to = append(to, map[string]string{"kind": "agent", "id": agent})
			}
		}
	}
	return to, nil
}

// post brings a member's Board post into the hub: an answer to a blocked task, a message in a mirrored thread,
// or a new thread when a root post mentions agents.
func (b *Bridge) post(m *Message, login string, owner *access.Caller) error {
	var thread, space string
	var to []map[string]string
	var err error
	if m.Re != nil {
		if thread, err = b.hubOf(*m.Re); thread == "" || err != nil {
			return err
		}
		var t *tasks.Task
		if err := b.db().Read(func(tx *store.Tx) (err error) {
			if err = tx.QueryRow(`SELECT space FROM threads WHERE id = ?`, thread).Scan(&space); err != nil {
				return err
			}
			t, err = tasks.Find(tx, thread)
			return err
		}); err != nil {
			return err
		}
		if t != nil && t.State == "blocked" {
			_, err := b.invoke(owner, "POST", "/v1/tasks/"+thread+"/answer", map[string]any{"text": clipTo(m.Text, 4000)})
			if err == nil {
				err = b.link(keyBack+m.ID, m.ID)
			}
			return err
		}
		to = append(to, map[string]string{"kind": "thread", "id": thread})
	} else if space, err = b.space(m.Channel); space == "" || err != nil {
		return err
	}
	named, err := b.mentioned(m.Text, space)
	if err != nil {
		return err
	}
	if to = append(to, named...); len(to) == 0 {
		return nil
	}
	agent, err := b.relay(login, space, owner)
	if err != nil {
		return err
	}
	envelope := map[string]any{"id": keyBack + m.ID, "from": agent, "to": to, "act": "say",
		"text": clipTo(cmp.Or(m.Text, "(attachment on the Board)"), 4000)}
	if thread != "" {
		envelope["thread"] = thread
	}
	sent, err := b.invoke(&access.Caller{Agent: agent, Owner: login, Role: "agent", Space: space}, "POST", "/v1/send", envelope)
	if err != nil {
		return err
	}
	var s struct{ Message struct{ ID, Thread string } }
	json.Unmarshal(sent, &s)
	if m.Re == nil {
		if err := b.link(s.Message.Thread, m.ID); err != nil {
			return err
		}
		return nil
	}
	return b.link(s.Message.ID, m.ID)
}

// relay is the agent a member speaks through from the Board in one repository, registered on first use.
func relayID(login, space string) string {
	sum := sha256.Sum256([]byte(space))
	return login + "/board#" + hex.EncodeToString(sum[:4])
}

func relayed(agent string) bool {
	_, rest, _ := strings.Cut(agent, "/")
	return strings.HasPrefix(rest, "board#")
}

func (b *Bridge) relay(login, space string, owner *access.Caller) (string, error) {
	agent := relayID(login, space)
	var one int
	err := b.db().Read(func(tx *store.Tx) error {
		return tx.QueryRow(`SELECT 1 FROM agents WHERE id = ? AND revoked_ms IS NULL`, agent).Scan(&one)
	})
	if err == nil || !errors.Is(err, sql.ErrNoRows) {
		return agent, err
	}
	_, err = b.invoke(owner, "POST", "/v1/agents/register", map[string]any{"agent": agent, "owner": login,
		"space": space, "kind": "human", "name": login + " on the Board"})
	return agent, err
}
