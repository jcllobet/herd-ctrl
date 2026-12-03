// Package board mirrors the hub onto a Board (herdctrl.com) and lets people answer from it.
//
// Out: each repository is a channel, each hub thread a Board thread, each message a reply, each task a task
// card the bridge claims, blocks and completes as the hub's task moves, and each work record a reply with the
// record attached. Every write carries an idempotency key, so replaying the hub's log changes nothing.
//
// In, from network members signed in to the Board: a reply in a mirrored thread reaches its agents, a reply
// to a blocked task answers it, a card assigned to pastor becomes a hub task, and a canceled card cancels its
// task. The hub decides every move; the Board is its mirror.
package board

import (
	"cmp"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

const (
	pastor  = "pastor" // the profile task cards are made, claimed and moved as
	keyFrom = "pastor-"
	keyBack = "board-" // hub ids of what came from the Board
	textMax = 10000
)

type Bridge struct {
	Hub   *hub.Hub
	Board *Client
	Lease time.Duration // how long each claim on a card lasts; renewed at half

	me Me
}

func (b *Bridge) db() *store.DB { return b.Hub.DB }

// Run follows both logs until ctx ends. Everything is handled on this one goroutine, so a write and the
// Board event it causes are never handled out of order.
func (b *Bridge) Run(ctx context.Context) error {
	if b.Lease == 0 {
		b.Lease = time.Hour
	}
	for {
		me, err := b.Board.Me(ctx)
		if err == nil {
			b.me = me
			break
		}
		platform.Log("board.unreachable", "error", err)
		if !sleep(ctx, 10*time.Second) {
			return ctx.Err()
		}
	}
	batches := make(chan batch)
	go b.follow(ctx, batches)
	tick := time.NewTicker(30 * time.Second)
	defer tick.Stop()
	for {
		changed := b.db().Changed.Wait()
		if err := b.drainHub(ctx); err != nil {
			platform.Log("board.retry", "log", "hub", "error", err)
		}
		if err := b.renew(ctx); err != nil {
			platform.Log("board.retry", "log", "claims", "error", err)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-changed:
		case <-tick.C:
		case got := <-batches:
			b.drainBoard(ctx, got)
			close(got.done)
		}
	}
}

func sleep(ctx context.Context, d time.Duration) bool {
	select {
	case <-ctx.Done():
		return false
	case <-time.After(d):
		return true
	}
}

// settle says whether an error ends the work on one event: nil and a Board refusal do (the refusal is logged
// and the event skipped); anything else is retried from the same event.
func settle(err error, what ...any) error {
	var refused *Error
	if errors.As(err, &refused) && refused.Final() {
		platform.Log("board.refused", append(what, "error", err)...)
		return nil
	}
	var stopped *platform.Error
	if errors.As(err, &stopped) {
		platform.Log("board.skipped", append(what, "error", err)...)
		return nil
	}
	return err
}

func (b *Bridge) cursor(log string) (cursor string, err error) {
	err = b.db().Read(func(tx *store.Tx) error {
		err := tx.QueryRow(`SELECT cursor FROM board_cursors WHERE log = ?`, log).Scan(&cursor)
		if errors.Is(err, sql.ErrNoRows) {
			return nil
		}
		return err
	})
	return cursor, err
}

func (b *Bridge) advance(log, cursor string) error {
	return b.db().Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`INSERT INTO board_cursors(log, cursor) VALUES (?, ?)
			ON CONFLICT(log) DO UPDATE SET cursor = excluded.cursor`, log, cursor)
		return err
	})
}

func (b *Bridge) drainHub(ctx context.Context) error {
	for {
		cursor, err := b.cursor("hub")
		if err != nil {
			return err
		}
		var batch []events.Event
		if err := b.db().Read(func(tx *store.Tx) (err error) {
			batch, err = events.After(tx, "", cursor)
			return err
		}); err != nil || len(batch) == 0 {
			return err
		}
		for _, e := range batch {
			if err := settle(b.out(ctx, e), "event", e.ID, "type", e.Type); err != nil {
				return err
			}
			if err := b.advance("hub", e.ID); err != nil {
				return err
			}
		}
	}
}

// out mirrors one hub event onto the Board.
func (b *Bridge) out(ctx context.Context, e events.Event) error {
	data := e.DataMap()
	switch {
	case e.Type == "thread.opened":
		_, err := b.root(ctx, *e.Thread)
		return err
	case e.Type == "message.sent":
		id, _ := data["id"].(string)
		return b.message(ctx, id)
	case e.Type == "record.posted":
		task, _ := data["task"].(string)
		seq, _ := data["seq"].(float64)
		return b.record(ctx, task, int64(seq))
	case strings.HasPrefix(e.Type, "task.") && e.Thread != nil:
		return b.converge(ctx, *e.Thread)
	}
	return nil
}

func (b *Bridge) linked(hubID string) (board string, err error) {
	err = b.db().Read(func(tx *store.Tx) error {
		err := tx.QueryRow(`SELECT board_id FROM board_links WHERE hub_id = ?`, hubID).Scan(&board)
		if errors.Is(err, sql.ErrNoRows) {
			return nil
		}
		return err
	})
	return board, err
}

func (b *Bridge) hubOf(boardID string) (hubID string, err error) {
	err = b.db().Read(func(tx *store.Tx) error {
		err := tx.QueryRow(`SELECT hub_id FROM board_links WHERE board_id = ?`, boardID).Scan(&hubID)
		if errors.Is(err, sql.ErrNoRows) {
			return nil
		}
		return err
	})
	return hubID, err
}

func (b *Bridge) link(hubID, boardID string) error {
	return b.db().Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`INSERT OR IGNORE INTO board_links(hub_id, board_id) VALUES (?, ?)`, hubID, boardID)
		return err
	})
}

var notInChannel = regexp.MustCompile(`[^a-z0-9_-]+`)

// Channel is a repository's Board channel, named as herdctrl names a GitHub repository's, so the people who
// can read the repository can read its channel: github.com/acme/payments is repo/acme/payments.
func Channel(space string) string {
	if space == access.Network {
		return access.Network
	}
	parts := strings.Split(space, "/")
	if len(parts) > 1 && strings.Contains(parts[0], ".") {
		parts = parts[1:]
	}
	for i, p := range parts {
		p = strings.Trim(notInChannel.ReplaceAllString(strings.ToLower(p), "-"), "-")
		if p == "" {
			p = "x"
		}
		if p[0] == '_' || p[0] == '-' {
			p = "x" + p
		}
		parts[i] = p
	}
	return "repo/" + strings.Join(parts, "/")
}

func (b *Bridge) channel(space string) (string, error) {
	name := Channel(space)
	return name, b.db().Write(func(tx *store.Tx) error {
		var held string
		err := tx.QueryRow(`SELECT space FROM board_channels WHERE channel = ?`, name).Scan(&held)
		if errors.Is(err, sql.ErrNoRows) {
			_, err = tx.Exec(`INSERT INTO board_channels(channel, space) VALUES (?, ?)`, name, space)
			return err
		}
		if err == nil && held != space {
			return platform.Errorf("invalid_state", "Rename one of the repositories.",
				"%s and %s both map to Board channel %s", held, space, name)
		}
		return err
	})
}

func (b *Bridge) space(channel string) (space string, err error) {
	err = b.db().Read(func(tx *store.Tx) error {
		err := tx.QueryRow(`SELECT space FROM board_channels WHERE channel = ?`, channel).Scan(&space)
		if errors.Is(err, sql.ErrNoRows) {
			return nil
		}
		return err
	})
	return space, err
}

var nonAlnum = regexp.MustCompile(`[^a-z0-9]+`)

// Profile is the Board profile a hub actor writes as: jan/claude-code#4f2a is jan-claude-code-4f2a, the hub
// itself is pastor. A Board profile is a letter, then up to 31 letters, numbers or hyphens.
func Profile(actor string) string {
	if actor == access.Hub {
		return pastor
	}
	p := strings.Trim(nonAlnum.ReplaceAllString(strings.ToLower(actor), "-"), "-")
	if p == "" || p[0] < 'a' || p[0] > 'z' {
		p = "p" + p
	}
	if len(p) > 32 {
		p = strings.TrimRight(p[:32], "-")
	}
	return p
}

// as is the profile header a hub actor writes with, carrying the Board's own avatar for its harness.
func (b *Bridge) as(actor string) string {
	p := Profile(actor)
	for _, harness := range []string{"claude", "codex"} {
		if strings.Contains(actor, "/"+harness) {
			return fmt.Sprintf(`%s; avatar="%s/avatars/%s"`, p, strings.TrimRight(b.Board.URL, "/"), harness)
		}
	}
	return p
}

func clip(text string) string {
	if len(text) <= textMax {
		return text
	}
	cut := textMax - len("\n…")
	for cut > 0 && (text[cut]&0xC0) == 0x80 {
		cut--
	}
	return text[:cut] + "\n…"
}

// root is the Board message a hub thread hangs from, posted on first need: a task card for a task's thread, a
// plain root for any other. "" for a thread still out of sight, such as an unaccepted suggestion's.
func (b *Bridge) root(ctx context.Context, thread string) (string, error) {
	if card, err := b.linked(thread); card != "" || err != nil {
		return card, err
	}
	var space, app, topic, opener string
	var task *tasks.Task
	if err := b.db().Read(func(tx *store.Tx) (err error) {
		err = tx.QueryRow(`SELECT space, app, topic, opened_by FROM threads WHERE id = ?`, thread).
			Scan(&space, &app, &topic, &opener)
		if err == nil && app == "task" {
			task, err = tasks.Find(tx, thread)
		}
		return err
	}); errors.Is(err, sql.ErrNoRows) {
		return "", nil
	} else if err != nil {
		return "", err
	}
	channel, err := b.channel(space)
	if err != nil {
		return "", err
	}
	var made Message
	if app == "task" {
		if task == nil || task.State == "suggested" || task.State == "declined" {
			return "", nil
		}
		profile := b.as(access.Hub)
		made, err = b.Board.NewTask(ctx, profile, map[string]any{"channel": channel, "id": keyFrom + thread,
			"text":   clip(fmt.Sprintf("%s\n\nOpened by `%s` in Pastor.", task.Text, opener)),
			"labels": map[string]string{"pastor.task": thread}, "for": b.me.Principal + "+" + pastor})
		if err != nil {
			return "", err
		}
	} else {
		profile := b.as(opener)
		if made, err = b.Board.Post(ctx, profile, map[string]any{"channel": channel, "id": keyFrom + thread,
			"text": clip(cmp.Or(topic, "("+app+")"))}); err != nil {
			return "", err
		}
	}
	return made.ID, b.link(thread, made.ID)
}

type hubMessage struct {
	ID, Thread, From, Act, Text string
}

func (b *Bridge) message(ctx context.Context, id string) error {
	if done, err := b.linked(id); done != "" || err != nil {
		return err
	}
	var m hubMessage
	if err := b.db().Read(func(tx *store.Tx) error {
		var body string
		if err := tx.QueryRow(`SELECT body FROM messages WHERE id = ?`, id).Scan(&body); err != nil {
			return err
		}
		return json.Unmarshal([]byte(body), &m)
	}); errors.Is(err, sql.ErrNoRows) {
		return nil
	} else if err != nil {
		return err
	}
	if relayed(m.From) {
		return nil
	}
	root, err := b.root(ctx, m.Thread)
	if root == "" || err != nil {
		return err
	}
	profile := b.as(m.From)
	posted, err := b.Board.Post(ctx, profile, map[string]any{"re": root, "id": keyFrom + m.ID,
		"text": clip(cmp.Or(m.Text, "("+m.Act+")"))})
	if err != nil {
		return err
	}
	return b.link(m.ID, posted.ID)
}

func (b *Bridge) record(ctx context.Context, task string, seq int64) error {
	id := fmt.Sprintf("record-%s-%d", task, seq)
	if done, err := b.linked(id); done != "" || err != nil {
		return err
	}
	var kind, agent, body string
	if err := b.db().Read(func(tx *store.Tx) error {
		return tx.QueryRow(`SELECT kind, agent, body FROM work_records WHERE task = ? AND seq = ?`, task, seq).
			Scan(&kind, &agent, &body)
	}); err != nil {
		return err
	}
	root, err := b.root(ctx, task)
	if root == "" || err != nil {
		return err
	}
	var r struct {
		Note  string
		Files []struct{ Path string }
	}
	json.Unmarshal([]byte(body), &r)
	text := fmt.Sprintf("Work record %d (%s)", seq, kind)
	if r.Note != "" {
		text += ": " + r.Note
	}
	if len(r.Files) > 0 {
		paths := make([]string, len(r.Files))
		for i, f := range r.Files {
			paths[i] = "`" + f.Path + "`"
		}
		text += "\n\nFiles: " + strings.Join(paths, ", ")
	}
	file, err := b.Board.Upload(ctx, fmt.Sprintf("work-record-%d.json", seq), "application/json", []byte(body))
	if err != nil {
		return err
	}
	profile := b.as(agent)
	posted, err := b.Board.Post(ctx, profile, map[string]any{"re": root, "id": keyFrom + id, "text": clip(text),
		"attachments": []string{file}})
	if err != nil {
		return err
	}
	return b.link(id, posted.ID)
}
