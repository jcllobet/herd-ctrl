package delivery

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	defaultDeadlineS = 10 * 60
	maxDeadlineS     = 24 * 60 * 60
	askSchema        = "pastor.ask@1"
	forkSchema       = "pastor.fork_answer@1"
	askColumns       = "id, space, repo, asker, asked, state, reason, thread, question, answer, deadline_ms, created_ms"
)

var (
	ask = chart.Load("ask")
	// late says why a question still open at its deadline expired, by the state it was in.
	late = map[string]string{
		"posted":    "%s's daemon did not take the question before its deadline",
		"at_daemon": "%s's daemon took the question but started no answer before its deadline",
		"answering": "the fork of %s's session did not answer before the deadline",
	}
)

type askRow struct {
	ID, Space                        string
	Repo                             sql.NullString
	Asker, Asked, State              string
	Reason, Thread, Question, Answer sql.NullString
	DeadlineMS, CreatedMS            int64
}

func (a *askRow) view() map[string]any {
	return map[string]any{"ask": a.ID, "space": a.Space, "repo": store.Nullable(a.Repo), "asker": a.Asker, "asked": a.Asked,
		"state": a.State, "reason": store.Nullable(a.Reason), "thread": store.Nullable(a.Thread), "question": store.Nullable(a.Question),
		"answer": store.Nullable(a.Answer), "deadline_ms": a.DeadlineMS, "created_ms": a.CreatedMS}
}

func scanAsk(row store.Scanner) (*askRow, error) {
	a := &askRow{}
	return a, row.Scan(&a.ID, &a.Space, &a.Repo, &a.Asker, &a.Asked, &a.State, &a.Reason, &a.Thread, &a.Question,
		&a.Answer, &a.DeadlineMS, &a.CreatedMS)
}

func scanAsks(tx *store.Tx, where string, args ...any) ([]*askRow, error) {
	return store.Rows(tx, scanAsk, `SELECT `+askColumns+` FROM asks WHERE `+where, args...)
}

func askOf(tx *store.Tx, id string) (*askRow, error) {
	found, err := scanAsks(tx, `id = ?`, id)
	if err != nil || len(found) == 0 {
		return nil, err
	}
	return found[0], nil
}

func noAsk(id string) error {
	return platform.Errorf("not_found", "Use the ask id from pastor_ask or an ask wake.", "no question %s for you", id)
}

func moveAsk(tx *store.Tx, a *askRow, event, actor string, reason, answer any) (*askRow, error) {
	state, ok := ask.Take(a.State, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Drop it: the question was answered, refused or expired.",
			"question %s is %s, and %s does not apply", a.ID, a.State, strings.ToLower(event))
	}
	sets := map[string]any{"state": state, "updated_ms": platform.NowMS()}
	if reason != nil {
		sets["reason"] = reason
	}
	if answer != nil {
		sets["answer"] = answer
	}
	after, err := scanAsk(tx.Update("asks", sets, `id = ? AND state = ? RETURNING `+askColumns, a.ID, a.State))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, platform.Errorf("invalid_state", "Read it again.", "question %s moved while this was decided", a.ID)
	}
	if err != nil {
		return nil, err
	}
	if after.Thread.Valid {
		if _, err := events.Append(tx, after.Space, "ask.updated", actor, after.Thread.String, after.view()); err != nil {
			return nil, err
		}
	}
	platform.Log("ask.moved", "ask", a.ID, "was", a.State, "state", state, "reason", reason)
	return after, nil
}

// expireAsk ends a question and tells the asking agent (normal) and its owner (low), unless the asker
// may no longer read the repository.
func expireAsk(tx *store.Tx, a *askRow, reason, actor string) (*askRow, error) {
	after, err := moveAsk(tx, a, "EXPIRE", actor, reason, nil)
	if err != nil {
		return nil, err
	}
	text := fmt.Sprintf("Question %s from %s to %s expired: %s.", a.ID, a.Asker, a.Asked, reason)
	data := NoticeData(map[string]any{"notice": "ask_expired", "ask": a.ID, "reason": reason})
	why, err := access.Refusal(tx, a.Space, []string{a.Asker}, 0)
	if err != nil {
		return nil, err
	}
	to := []string{}
	if why == "" {
		to = []string{a.Asker}
	}
	if _, err := Tell(tx, Notice{Thread: a.Thread.String, Space: a.Space, To: to, Text: text, Data: data, Urgency: "normal"}); err != nil {
		return nil, err
	}
	if why == "" {
		if _, err := Tell(tx, Notice{Thread: a.Thread.String, Space: a.Space, To: []string{access.OwnerOf(a.Asker)}, Text: text,
			Data: data, Urgency: "low"}); err != nil {
			return nil, err
		}
	}
	return after, nil
}

// answering picks the agent that answers: the named agent, or the person's most recently seen session, in
// a repository the asker reads.
func answering(tx *store.Tx, asker, to, repo string) (string, string, error) {
	person := !access.IsAgentID(to)
	column, only := "id", ""
	if person {
		column, only = "owner", "AND role = 'agent' AND json_extract(card, '$.kind') = 'local_harness' "
	}
	rows, err := tx.Query(`SELECT id, space FROM agents WHERE `+column+` = ? AND `+access.AgentRows+`
		AND revoked_ms IS NULL AND space = coalesce(?, space) `+only+`ORDER BY coalesce(seen_ms, 0) DESC, id`, to, store.NullIfEmpty(repo))
	if err != nil {
		return "", "", err
	}
	var found [][2]string
	for rows.Next() {
		var id, space string
		if err := rows.Scan(&id, &space); err != nil {
			rows.Close()
			return "", "", err
		}
		found = append(found, [2]string{id, space})
	}
	rows.Close()
	for _, f := range found {
		why, err := access.Refusal(tx, f[1], []string{asker}, 0)
		if err != nil {
			return "", "", err
		}
		if why == "" {
			return f[0], f[1], nil
		}
	}
	where := " you can ask"
	if repo != "" {
		where += " in " + repo
	}
	hint := "Ask about a repository you can read where they have a session, or message them."
	if person {
		return "", "", platform.Errorf("not_found", hint, "%s has no agent%s", to, where)
	}
	return "", "", platform.Errorf("not_found", hint, "no agent %s%s", to, where)
}

type askBody struct {
	ID        string `json:"id"`
	To        string `json:"to"`
	Question  string `json:"question"`
	Repo      string `json:"repo"`
	DeadlineS int64  `json:"deadline_s"`
}

func insertAsk(tx *store.Tx, id, space, asker, asked string, deadline int64, state string, reason, thread, question any) (*askRow, error) {
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO asks(`+askColumns+`, updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)`,
		id, space, space, asker, asked, state, reason, thread, question, deadline, now, now); err != nil {
		return nil, err
	}
	platform.Log("ask.moved", "ask", id, "was", nil, "state", state, "reason", reason)
	return askOf(tx, id)
}

// Ask posts a question to another agent, answered by a read-only fork of its session; asking again with
// the same id (or the same open question) returns the one already asked.
func Ask(tx *store.Tx, c *access.Caller, b askBody) (map[string]any, error) {
	seed := b.ID
	if seed == "" {
		raw, _ := json.Marshal([]any{b.To, store.NullIfEmpty(b.Repo), b.Question})
		seed = string(raw)
	}
	id, err := DerivedID(tx, "q_", c.Agent, seed)
	if err != nil {
		return nil, err
	}
	earlier, err := askOf(tx, id)
	for err == nil && earlier != nil && b.ID == "" && ask.IsFinal(earlier.State) {
		if id, err = DerivedID(tx, "q_", c.Agent, id); err == nil {
			earlier, err = askOf(tx, id)
		}
	}
	if err != nil {
		return nil, err
	}
	if earlier != nil {
		return earlier.view(), nil
	}
	asked, space, err := answering(tx, c.Agent, b.To, hub.NormalizeSpace(b.Repo))
	if err != nil {
		return nil, err
	}
	if asked == c.Agent {
		return nil, platform.Errorf("invalid_input", "Ask another agent or person.", "$.to: names the asking agent itself")
	}
	seconds := b.DeadlineS
	if seconds == 0 {
		seconds = defaultDeadlineS
	}
	deadline := platform.NowMS() + min(seconds, maxDeadlineS)*1000
	card, err := registry.CardOf(tx, asked)
	if err != nil {
		return nil, err
	}
	why, err := access.Refusal(tx, space, []string{c.Agent, asked}, 0)
	if err != nil {
		return nil, err
	}
	if why == "" && card["kind"] != "local_harness" {
		why = asked + " has no session on a laptop to fork"
	}
	if why != "" {
		state, err := ask.Move(ask.Initial, "REFUSE")
		if err != nil {
			return nil, err
		}
		a, err := insertAsk(tx, id, space, c.Agent, asked, deadline, state, why, nil, nil)
		if err != nil {
			return nil, err
		}
		return a.view(), nil
	}
	thread, err := DerivedID(tx, "t_", space, id)
	if err != nil {
		return nil, err
	}
	if _, err := indexThread(tx, space, "chat", "Question for "+asked+" about "+space, c.Agent, thread, nil, true); err != nil {
		return nil, err
	}
	qid, err := DerivedID(tx, "m_", id)
	if err != nil {
		return nil, err
	}
	question := &Message{ID: qid, Space: space, Thread: thread, From: c.Agent, To: []Address{{"agent", asked}}, Act: "ask",
		Text: b.Question, ReplyByMS: &deadline, TTLMS: &deadline,
		Data: []map[string]any{{"schema": askSchema, "value": map[string]any{"ask": id, "repo": space}}}}
	if err := Compose(tx, question); err != nil {
		return nil, err
	}
	if _, err := Post(tx, question, nil); err != nil {
		return nil, err
	}
	a, err := insertAsk(tx, id, space, c.Agent, asked, deadline, ask.Initial, nil, thread, qid)
	if err != nil {
		return nil, err
	}
	if _, err := events.Append(tx, space, "ask.updated", c.Agent, thread, a.view()); err != nil {
		return nil, err
	}
	if shown, err := registry.ShownOf(tx, asked); err != nil {
		return nil, err
	} else if shown == registry.Limited {
		after, err := expireAsk(tx, a, fmt.Sprintf("%s is out of usage, so %s cannot answer now", access.OwnerOf(asked), asked), access.Hub)
		if err != nil {
			return nil, err
		}
		return after.view(), nil
	}
	if _, err := QueueWake(tx, WakeRequest{Agent: asked, Space: space, Thread: thread, Reason: WakeAsk, Ask: id,
		DeadlineMS: deadline}); err != nil {
		return nil, err
	}
	return a.view(), nil
}

// taken moves the question an ask wake carries: handed to the daemon, and answering once the wake is claimed.
func taken(tx *store.Tx, w *wakeRow) (any, error) {
	if w == nil {
		return nil, nil
	}
	if w.Reason != WakeAsk {
		return w.view(), nil
	}
	a, err := askOf(tx, w.Ask.String)
	if err != nil {
		return nil, err
	}
	if ask.IsFinal(a.State) {
		return nil, platform.Errorf("invalid_state", "Drop the wake.", "question %s is %s", a.ID, a.State)
	}
	if a.State == ask.Initial {
		if a, err = moveAsk(tx, a, "HAND_OVER", w.Agent, nil, nil); err != nil {
			return nil, err
		}
	}
	if w.State == "claimed" {
		if _, err := moveAsk(tx, a, "START_ANSWER", w.Agent, nil, nil); err != nil {
			return nil, err
		}
	}
	return w.view(), nil
}

func mine(tx *store.Tx, c *access.Caller, id string, askerToo bool) (*askRow, error) {
	a, err := askOf(tx, id)
	if err != nil {
		return nil, err
	}
	if a == nil || (a.Asked != c.Agent && !(askerToo && a.Asker == c.Agent)) {
		return nil, noAsk(id)
	}
	return a, nil
}

// Answer posts the fork's answer in the question's thread, to the asker, once.
func Answer(tx *store.Tx, c *access.Caller, id, text string) (map[string]any, error) {
	a, err := mine(tx, c, id, false)
	if err != nil {
		return nil, err
	}
	if a.State != "answering" {
		return nil, platform.Errorf("invalid_state", "Claim its wake first; an answer is posted once.",
			"question %s is %s, not answering", id, a.State)
	}
	fork := a.Asked + " (fork)"
	if err := registry.AddIdentity(tx, map[string]any{"agent": fork, "owner": access.OwnerOf(a.Asked), "name": fork}); err != nil {
		return nil, err
	}
	mid, err := DerivedID(tx, "m_", id, "answer")
	if err != nil {
		return nil, err
	}
	m := &Message{ID: mid, Space: a.Space, Thread: a.Thread.String, From: fork, To: []Address{{"agent", a.Asker}}, Act: "answer",
		Text: "[fork answer] " + text, InReplyTo: &a.Question.String,
		Data: []map[string]any{{"schema": forkSchema, "value": map[string]any{"ask": id, "agent": a.Asked}}}}
	if err := Compose(tx, m); err != nil {
		return nil, err
	}
	if _, err := Post(tx, m, []string{a.Asker}); err != nil {
		return nil, err
	}
	after, err := moveAsk(tx, a, "POST_ANSWER", c.Agent, nil, mid)
	if err != nil {
		return nil, err
	}
	return after.view(), nil
}

// Fail ends an open question the asked side cannot answer, with its reason.
func Fail(tx *store.Tx, c *access.Caller, id, reason string) (map[string]any, error) {
	a, err := mine(tx, c, id, false)
	if err != nil {
		return nil, err
	}
	if ask.IsFinal(a.State) {
		return nil, platform.Errorf("invalid_state", "Nothing more can happen to it.", "question %s is %s", id, a.State)
	}
	after, err := expireAsk(tx, a, reason, c.Agent)
	if err != nil {
		return nil, err
	}
	return after.view(), nil
}

func expireAsks(tx *store.Tx, now int64) error {
	due, err := scanAsks(tx, `state IN ('posted', 'at_daemon', 'answering') AND deadline_ms <= ?`, now)
	if err != nil {
		return err
	}
	for _, a := range due {
		if _, err := expireAsk(tx, a, fmt.Sprintf(late[a.State], a.Asked), access.Hub); err != nil {
			return err
		}
	}
	return nil
}

func showAsk(tx *store.Tx, c *access.Caller, id string) (map[string]any, error) {
	a, err := mine(tx, c, id, true)
	if err != nil {
		return nil, err
	}
	why, err := access.Refusal(tx, a.Space, []string{c.Agent}, 0)
	if err != nil {
		return nil, err
	}
	if why != "" {
		return nil, platform.Errorf("forbidden", "Ask an owner to fix access.", "question %s is closed to you: %s", id, why)
	}
	out := a.view()
	out["text"] = nil
	if a.Question.Valid {
		var text string
		err := tx.QueryRow(`SELECT json_extract(body, '$.text') FROM messages WHERE id = ?`, a.Question.String).Scan(&text)
		if err != nil && !errors.Is(err, sql.ErrNoRows) {
			return nil, err
		}
		if err == nil {
			out["text"] = text
		}
	}
	return out, nil
}

// asksAccessLost ends the open questions between login and someone the network no longer lets them reach.
func asksAccessLost(tx *store.Tx, login string) error {
	open, err := scanAsks(tx, `state IN ('posted', 'at_daemon', 'answering')
		AND (asker IN (SELECT id FROM agents WHERE owner = ?1) OR asked IN (SELECT id FROM agents WHERE owner = ?1))`, login)
	if err != nil {
		return err
	}
	for _, a := range open {
		why, err := access.Refusal(tx, a.Space, []string{a.Asker, a.Asked}, 0)
		if err != nil {
			return err
		}
		if why != "" {
			if _, err := expireAsk(tx, a, "not answered: "+why, access.Hub); err != nil {
				return err
			}
		}
	}
	return nil
}

func registerAsks(h *hub.Hub) {
	agents := []string{"agent", "hosted"}
	take := func(f func(tx *store.Tx, c *access.Caller, id string) (*wakeRow, error)) func(ctx *hub.Ctx) (any, error) {
		return func(ctx *hub.Ctx) (any, error) {
			return hub.Write(ctx, func(tx *store.Tx) (any, error) {
				w, err := f(tx, ctx.Caller, ctx.Query["id"])
				if err != nil {
					return nil, err
				}
				return taken(tx, w)
			})
		}
	}
	h.Add("delivery",
		hub.Route{Method: "POST", Path: "/v1/ask", Roles: agents, Scope: hub.Network, Schema: "ask_request@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b askBody
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (any, error) { return Ask(tx, ctx.Caller, b) })
			}},
		hub.Route{Method: "GET", Path: "/v1/asks/{id}", Roles: agents, Scope: hub.Network,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return showAsk(tx, ctx.Caller, ctx.Query["id"]) })
			}},
		hub.Route{Method: "POST", Path: "/v1/asks/{id}/answer", Roles: []string{"agent"}, Scope: hub.Network,
			Schema: "ask_answer@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Text string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (any, error) { return Answer(tx, ctx.Caller, ctx.Query["id"], b.Text) })
			}},
		hub.Route{Method: "POST", Path: "/v1/asks/{id}/fail", Roles: []string{"agent"}, Scope: hub.Network,
			Schema: "ask_fail@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Reason string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (any, error) { return Fail(tx, ctx.Caller, ctx.Query["id"], b.Reason) })
			}},
		hub.Route{Method: "POST", Path: "/v1/wakes/{id}/ack", Roles: agents, Scope: hub.Own, Schema: "wake_take@1",
			Handle: take(ackWake)},
		hub.Route{Method: "POST", Path: "/v1/wakes/{id}/claim", Roles: agents, Scope: hub.Own, Schema: "wake_take@1",
			Handle: take(claimWake)},
	)
}
