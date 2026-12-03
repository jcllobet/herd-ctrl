package board

import (
	"context"
	"database/sql"
	"errors"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

// card is the Board state each hub task state shows as. A task between agents (paused, offered) is ready on
// the Board but assigned to pastor, so no Board worker takes it.
var card = map[string]string{"ready": "ready", "paused": "ready", "offered": "ready", "working": "claimed",
	"checkin": "claimed", "blocked": "blocked", "completed": "completed", "canceled": "canceled"}

var finished = map[string]bool{"completed": true, "canceled": true, "failed": true}

type held struct {
	epoch int64
	token string
}

func (b *Bridge) claimOf(id string) (*held, error) {
	var h held
	err := b.db().Read(func(tx *store.Tx) error {
		return tx.QueryRow(`SELECT epoch, token FROM board_claims WHERE card = ?`, id).Scan(&h.epoch, &h.token)
	})
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return &h, err
}

func (b *Bridge) hold(id string, c *Claim) error {
	return b.db().Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`INSERT INTO board_claims(card, epoch, token, until_ms) VALUES (?, ?, ?, ?)
			ON CONFLICT(card) DO UPDATE SET epoch = excluded.epoch, token = excluded.token, until_ms = excluded.until_ms`,
			id, c.Epoch, c.Token, c.Until.UnixMilli())
		return err
	})
}

func (b *Bridge) drop(id string) error {
	return b.db().Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`DELETE FROM board_claims WHERE card = ?`, id)
		return err
	})
}

// converge moves a task's card, one Board verb at a time, until it shows what the task is in the hub now.
// It reads both sides afresh, so it can run for any event of the task, any number of times.
func (b *Bridge) converge(ctx context.Context, id string) error {
	var t *tasks.Task
	if err := b.db().Read(func(tx *store.Tx) (err error) {
		t, err = tasks.Find(tx, id)
		return err
	}); err != nil || t == nil {
		return err
	}
	want, shown := card[t.State]
	if !shown {
		return nil
	}
	id, err := b.root(ctx, t.ID)
	if id == "" || err != nil {
		return err
	}
	now, err := b.Board.Message(ctx, id)
	if err != nil || now.Task == nil {
		return err
	}
	state := now.Task.State
	for range 4 {
		if state == want || finished[state] {
			break
		}
		claim, err := b.claimOf(id)
		if err != nil {
			return err
		}
		if state == "claimed" && claim == nil {
			platform.Log("board.claim_unknown", "task", t.ID, "card", id)
			return nil
		}
		verb, body := next(state, want, t, claim, int(b.Lease.Seconds()))
		got, err := b.Board.Move(ctx, pastor, id, verb, body)
		var lost *Error
		if errors.As(err, &lost) && lost.Code == "claim_lost" {
			return errors.Join(b.drop(id), err) // the next pass reads the card again
		}
		if err != nil {
			return err
		}
		switch verb {
		case "claim":
			err, state = b.hold(id, got), "claimed"
		case "unblock", "release":
			err, state = b.drop(id), "ready"
		case "block":
			err, state = b.drop(id), "blocked"
		default:
			err, state = b.drop(id), want
		}
		if err != nil {
			return err
		}
	}
	return b.label(ctx, id, now.Labels, t)
}

// next is the one verb that brings a card in state a step closer to want.
func next(state, want string, t *tasks.Task, claim *held, lease int) (string, map[string]any) {
	fence := func(more map[string]any) map[string]any {
		if claim != nil {
			more["epoch"], more["token"] = claim.epoch, claim.token
		}
		return more
	}
	switch {
	case want == "canceled":
		return "cancel", map[string]any{"reason": "canceled in Pastor"}
	case state == "blocked":
		return "unblock", nil
	case want == "blocked":
		reason := "waiting for a person"
		if t.Question != nil {
			reason = *t.Question
		}
		return "block", fence(map[string]any{"reason": clipTo(reason, 1000), "kind": "question"})
	case state == "ready":
		return "claim", map[string]any{"lease": lease}
	case want == "completed":
		result := "completed"
		if t.Result != nil && *t.Result != "" {
			result = *t.Result
		}
		return "complete", fence(map[string]any{"result": clipTo(result, 1000)})
	default:
		return "release", fence(map[string]any{})
	}
}

func clipTo(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}

// label writes the hub state and the agent working on it, which the Board's own states cannot say.
func (b *Bridge) label(ctx context.Context, id string, have map[string]string, t *tasks.Task) error {
	want := map[string]string{"pastor.state": t.State, "pastor.agent": "-"}
	if t.Controller != nil {
		want["pastor.agent"] = *t.Controller
	}
	set := map[string]string{}
	for k, v := range want {
		if have[k] != v {
			set[k] = v
		}
	}
	if len(set) == 0 {
		return nil
	}
	return b.Board.Label(ctx, pastor, id, set)
}

// renew extends each claim in its second half, and lets go of one the Board took back.
func (b *Bridge) renew(ctx context.Context) error {
	type due struct {
		card string
		held
	}
	var list []due
	if err := b.db().Read(func(tx *store.Tx) (err error) {
		list, err = store.Rows(tx, func(r store.Scanner) (d due, err error) {
			return d, r.Scan(&d.card, &d.epoch, &d.token)
		}, `SELECT card, epoch, token FROM board_claims WHERE until_ms < ?`, time.Now().Add(b.Lease/2).UnixMilli())
		return err
	}); err != nil {
		return err
	}
	for _, d := range list {
		var until struct{ Until time.Time }
		err := b.Board.call(ctx, "POST", "/tasks/"+d.card+"/renew", pastor,
			map[string]any{"epoch": d.epoch, "token": d.token, "lease": int(b.Lease.Seconds())}, &until)
		var lost *Error
		if errors.As(err, &lost) && lost.Final() {
			if err := b.drop(d.card); err != nil {
				return err
			}
			task, err := b.hubOf(d.card)
			if err != nil {
				return err
			}
			if err := settle(b.converge(ctx, task), "task", task); err != nil {
				return err
			}
			continue
		}
		if err != nil {
			return err
		}
		if err := b.hold(d.card, &Claim{Epoch: d.epoch, Token: d.token, Until: until.Until}); err != nil {
			return err
		}
	}
	return nil
}
