package tasks

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

var (
	suggestionChart = chart.Load("suggestion")
	told            = map[string]string{"accepted": "was accepted by {who}", "declined": "was declined by {who}: {reason}",
		"completed": "is completed", "canceled": "was canceled"}
)

// A suggestion is a task or thread a member who cannot read a repository offers it; a reader accepts or declines it.
type suggestionRow struct {
	ID, Space, Kind, By, State, Text string
	DecidedBy, Reason                *string
	Names                            []string
	CreatedMS, UpdatedMS             int64
}

func noSuggestion(id string) error {
	return platform.Errorf("not_found", "Use an id from GET /v1/suggestions.", "no suggestion %s", id)
}

func suggestionOf(tx *store.Tx, id string) (*suggestionRow, error) {
	s := &suggestionRow{}
	var names string
	err := tx.QueryRow(`SELECT id, space, kind, by, state, decided_by, reason, text, names, created_ms, updated_ms
		FROM suggestions WHERE id = ?`, id).Scan(&s.ID, &s.Space, &s.Kind, &s.By, &s.State, &s.DecidedBy, &s.Reason, &s.Text,
		&names, &s.CreatedMS, &s.UpdatedMS)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	json.Unmarshal([]byte(names), &s.Names)
	return s, err
}

func mustSuggestion(tx *store.Tx, id string) (*suggestionRow, error) {
	s, err := suggestionOf(tx, id)
	if err == nil && s == nil {
		err = noSuggestion(id)
	}
	return s, err
}

func (s *suggestionRow) view() map[string]any {
	return map[string]any{"id": s.ID, "repo": s.Space, "kind": s.Kind, "by": s.By, "state": s.State,
		"decided_by": s.DecidedBy, "reason": s.Reason, "text": s.Text, "at_ms": s.CreatedMS, "updated_ms": s.UpdatedMS}
}

func titleOf(tx *store.Tx, id string) (string, error) {
	var topic string
	err := tx.QueryRow(`SELECT topic FROM threads WHERE id = ?`, id).Scan(&topic)
	return topic, err
}

func taskStateOf(tx *store.Tx, id string) (any, error) {
	t, err := Find(tx, id)
	if t == nil || err != nil {
		return nil, err
	}
	return t.State, nil
}

// show is the suggestion with its title and, for a task, the task's state.
func show(tx *store.Tx, id string) (map[string]any, error) {
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return nil, err
	}
	out := s.view()
	if out["title"], err = titleOf(tx, id); err != nil {
		return nil, err
	}
	out["task_state"], err = taskStateOf(tx, id)
	return out, err
}

func pick(m map[string]any, keys ...string) map[string]any {
	out := map[string]any{}
	for _, k := range keys {
		out[k] = m[k]
	}
	return out
}

func mineView(tx *store.Tx, id string) (map[string]any, error) {
	shown, err := show(tx, id)
	if err != nil {
		return nil, err
	}
	return pick(shown, "id", "repo", "kind", "title", "state", "decided_by", "reason", "task_state"), nil
}

// announce streams a suggestion to the people who read its repository, and again, without its text or title,
// to its submitter's person in the network space.
func announce(tx *store.Tx, id, typ, actor, title string) error {
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return err
	}
	shown := s.view()
	if shown["task_state"], err = taskStateOf(tx, id); err != nil {
		return err
	}
	if title == "" {
		if title, err = titleOf(tx, id); err != nil {
			return err
		}
	}
	whole := map[string]any{"title": title}
	for k, v := range shown {
		whole[k] = v
	}
	if _, err := events.Append(tx, s.Space, typ, actor, id, whole); err != nil {
		return err
	}
	delete(shown, "text")
	_, err = events.Append(tx, access.Network, "suggestion.updated", actor, "", shown)
	return err
}

func suggest(tx *store.Tx, id, space, kind, by, title, text string, names []string) error {
	if names == nil {
		names = []string{}
	}
	listed, _ := json.Marshal(names)
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO suggestions(id, space, kind, by, state, text, names, created_ms, updated_ms)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, id, space, kind, by, suggestionChart.Initial, platform.Truncate(text, 4000), string(listed), now, now); err != nil {
		return err
	}
	platform.Log("suggestion.created", "suggestion", id, "space", space, "kind", kind, "by", by)
	return announce(tx, id, "suggestion.created", by, title)
}

// tell lets the agent that made a suggestion know what became of it, in its own suggestions thread.
func tell(tx *store.Tx, id, what string) error {
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return err
	}
	who, reason := "a reader", "no reason given"
	if s.DecidedBy != nil {
		who = *s.DecidedBy
	}
	if s.Reason != nil {
		reason = *s.Reason
	}
	text := fmt.Sprintf("Your suggestion %s for %s %s.", s.ID, s.Space,
		strings.NewReplacer("{who}", who, "{reason}", reason).Replace(told[what]))
	platform.Log("suggestion.told", "suggestion", s.ID, "told", what, "submitter", s.By)
	if !access.IsAgentID(s.By) {
		return nil
	}
	space, err := registry.AgentSpace(tx, s.By)
	if err != nil || space == "" {
		return err
	}
	if why, err := access.Refusal(tx, space, []string{s.By}, 0); why != "" || err != nil {
		return err
	}
	thread, err := delivery.DerivedID(tx, "t_", space, "suggestions", s.By)
	if err != nil {
		return err
	}
	var one int
	if tx.QueryRow(`SELECT 1 FROM threads WHERE id = ?`, thread).Scan(&one) != nil {
		if err := delivery.HubIdentity(tx); err != nil {
			return err
		}
		if _, err := delivery.OpenThread(tx, space, "chat", "Suggestions from "+s.By, access.Hub, []string{s.By}, nil, thread); err != nil {
			return err
		}
	}
	_, err = delivery.Notify(tx, delivery.Notice{Thread: thread, Space: space, To: []string{s.By}, Urgency: "normal", Text: text,
		Data: delivery.NoticeData(map[string]any{"notice": "suggestion_" + what, "suggestion": s.ID, "repo": s.Space})})
	return err
}

func decided(tx *store.Tx, id, state, actor string, reason *string) error {
	var by any
	if actor != access.Hub {
		by = access.OwnerOf(actor)
	}
	if _, err := tx.Exec(`UPDATE suggestions SET state = ?, decided_by = ?, reason = ?, updated_ms = ? WHERE id = ?`,
		state, by, reason, platform.NowMS(), id); err != nil {
		return err
	}
	platform.Log("suggestion.moved", "suggestion", id, "state", state, "actor", actor)
	return announce(tx, id, "suggestion.updated", actor, "")
}

// decide moves a thread suggestion, which has no task to move it, on the suggestion chart.
func decide(tx *store.Tx, s *suggestionRow, event, actor string, reason *string) error {
	to, err := suggestionChart.Move(s.State, event)
	if err != nil {
		return err
	}
	return decided(tx, s.ID, to, actor, reason)
}

// followed keeps a task suggestion in step with its task: the task's move is the suggestion's move.
func followed(tx *store.Tx, before, after *Task, event, actor string) error {
	s, err := suggestionOf(tx, after.ID)
	if s == nil || err != nil {
		return err
	}
	if moved, ok := suggestionChart.Take(s.State, event); ok {
		reason := s.Reason
		if moved == "declined" {
			reason = after.Result
		}
		if err := decided(tx, s.ID, moved, actor, reason); err != nil {
			return err
		}
		if told[moved] != "" {
			return tell(tx, s.ID, moved)
		}
		return nil
	}
	if after.Final() && !before.Final() && s.State == "accepted" {
		if err := announce(tx, s.ID, "suggestion.updated", actor, ""); err != nil {
			return err
		}
		return tell(tx, s.ID, after.State)
	}
	return nil
}

// deliverThread posts a thread's opening text from author to the agents and people it names, who join it.
func deliverThread(tx *store.Tx, space, thread string, names []string, author, text string) error {
	to, err := network.Reachable(tx, space, author, names)
	if err != nil {
		return err
	}
	var recipients []string
	for _, name := range to {
		if name != author {
			recipients = append(recipients, name)
		}
	}
	for _, name := range append([]string{author}, recipients...) {
		if !access.IsAgentID(name) {
			continue
		}
		if _, err := delivery.Join(tx, thread, space, name, "party", nil); err != nil {
			var pe *platform.Error
			if !errors.As(err, &pe) {
				return err
			}
			platform.Log("thread.join_skipped", "thread", thread, "agent", name, "error", pe.Code)
		}
	}
	id, err := delivery.DerivedID(tx, "m_", thread, "opening")
	if err != nil {
		return err
	}
	m := &delivery.Message{ID: id, Space: space, Thread: thread, From: author, To: []delivery.Address{{Kind: "thread", ID: thread}},
		Act: "say", Text: platform.Truncate(text, 4000), Urgency: "normal"}
	if err := delivery.Compose(tx, m); err != nil {
		return err
	}
	_, err = delivery.Post(tx, m, recipients)
	platform.Log("thread.delivered", "thread", thread, "recipients", len(recipients))
	return err
}

func accept(tx *store.Tx, c *access.Caller, id, note, by string) (map[string]any, error) {
	if err := c.ActsFor(by); err != nil {
		return nil, err
	}
	who := c.Owner
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return nil, err
	}
	if s.State == "accepted" {
		return show(tx, id)
	}
	if s.State != suggestionChart.Initial {
		return nil, platform.Errorf("invalid_state", "Accept a suggestion that waits.", "suggestion %s is %s", id, s.State)
	}
	if s.Kind == "task" {
		t, err := Get(tx, id)
		if err != nil {
			return nil, err
		}
		after, err := Move(tx, t, "ACCEPT", who, nil)
		if err != nil {
			return nil, err
		}
		if err := offer(tx, after, ""); err != nil {
			return nil, err
		}
	} else {
		if err := decide(tx, s, "ACCEPT", who, nil); err != nil {
			return nil, err
		}
		thread, err := delivery.ThreadView(tx, id, s.Space)
		if err != nil {
			return nil, err
		}
		if _, err := events.Append(tx, s.Space, "thread.opened", s.By, id, thread); err != nil {
			return nil, err
		}
		if err := deliverThread(tx, s.Space, id, s.Names, who,
			fmt.Sprintf("Suggestion by %s, accepted by %s:\n%s", access.OwnerOf(s.By), who, s.Text)); err != nil {
			return nil, err
		}
		if err := tell(tx, id, "accepted"); err != nil {
			return nil, err
		}
	}
	if note != "" {
		if _, err := tx.Exec(`UPDATE suggestions SET reason = ? WHERE id = ?`, note, id); err != nil {
			return nil, err
		}
	}
	platform.Log("suggestion.accepted", "suggestion", id, "by", who, "kind", s.Kind)
	return show(tx, id)
}

func decline(tx *store.Tx, c *access.Caller, id, why, by string) (map[string]any, error) {
	if err := c.ActsFor(by); err != nil {
		return nil, err
	}
	who := c.Owner
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return nil, err
	}
	reason := platform.Truncate(fmt.Sprintf("declined by %s: %s", who, why), 1000)
	if s.State == "declined" {
		return show(tx, id)
	}
	if s.State != suggestionChart.Initial {
		return nil, platform.Errorf("invalid_state", "Decline a suggestion that waits.", "suggestion %s is %s", id, s.State)
	}
	if s.Kind == "task" {
		t, err := Get(tx, id)
		if err != nil {
			return nil, err
		}
		if _, err := Move(tx, t, "DECLINE", who, map[string]any{"result": reason}); err != nil {
			return nil, err
		}
	} else {
		if err := decide(tx, s, "DECLINE", who, &reason); err != nil {
			return nil, err
		}
		if err := tell(tx, id, "declined"); err != nil {
			return nil, err
		}
	}
	platform.Log("suggestion.declined", "suggestion", id, "by", who, "kind", s.Kind)
	return show(tx, id)
}

// moveSuggestion takes a submitter's own move, a withdrawal or a resubmission, on the task or the suggestion.
func moveSuggestion(tx *store.Tx, s *suggestionRow, event string) error {
	if s.Kind == "thread" {
		return decide(tx, s, event, s.By, s.Reason)
	}
	t, err := Get(tx, s.ID)
	if err != nil {
		return err
	}
	_, err = Move(tx, t, event, s.By, nil)
	return err
}

func withdraw(tx *store.Tx, c *access.Caller, id string) (map[string]any, error) {
	s, err := mustSuggestion(tx, id)
	if err != nil {
		return nil, err
	}
	if access.OwnerOf(s.By) != c.Owner {
		return nil, noSuggestion(id)
	}
	if s.State == "withdrawn" {
		return mineView(tx, id)
	}
	if _, ok := suggestionChart.Next(s.State, "WITHDRAW"); !ok {
		return nil, platform.Errorf("invalid_state", "Withdraw a suggestion that waits or was declined.", "suggestion %s is %s", id, s.State)
	}
	if err := moveSuggestion(tx, s, "WITHDRAW"); err != nil {
		return nil, err
	}
	return mineView(tx, id)
}

func listing(tx *store.Tx, c *access.Caller, query map[string]string) (map[string]any, error) {
	var out []map[string]any
	if query["mine"] != "" {
		rows, err := tx.Strings(`SELECT id FROM suggestions WHERE by = ? OR substr(by, 1, ?) = ? ORDER BY created_ms, id`,
			c.Owner, len(c.Owner)+1, c.Owner+"/")
		if err != nil {
			return nil, err
		}
		for _, id := range rows {
			v, err := mineView(tx, id)
			if err != nil {
				return nil, err
			}
			out = append(out, v)
		}
	} else {
		if c.IsAgent() {
			return nil, platform.Errorf("forbidden", "Add mine=1, or ask a person who reads the repository.",
				"agents read only the suggestions they made")
		}
		space := hub.NormalizeSpace(query["repo"])
		rows, err := tx.Strings(`SELECT id FROM suggestions WHERE space = ? ORDER BY created_ms, id`, space)
		if err != nil {
			return nil, err
		}
		for _, id := range rows {
			v, err := show(tx, id)
			if err != nil {
				return nil, err
			}
			out = append(out, pick(v, "id", "kind", "title", "text", "by", "state", "at_ms"))
		}
		platform.Log("suggestion.listed", "space", space, "person", c.Owner, "suggestions", len(rows))
	}
	if out == nil {
		out = []map[string]any{}
	}
	return map[string]any{"suggestions": out}, nil
}

type submission struct {
	Repo, Kind, Title, Text, ID string
	With                        []string
}

// submitSuggestion makes a task or thread: a suggestion when the caller cannot read the repository, else at once.
// The same id again answers what it made, or resubmits a declined suggestion.
func submitSuggestion(tx *store.Tx, c *access.Caller, b submission) (map[string]any, error) {
	space := hub.NormalizeSpace(b.Repo)
	var one int
	if tx.QueryRow(`SELECT 1 FROM agents WHERE space = ? LIMIT 1`, space).Scan(&one) != nil {
		return nil, platform.Errorf("not_found", "Name a repository whose agents joined the network.", "no repository %s in this network", space)
	}
	who := identity(c)
	by, err := authorOf(tx, space, who)
	if err != nil {
		return nil, err
	}
	id := platform.NewID("t_")
	if b.ID != "" {
		if id, err = delivery.DerivedID(tx, "t_", space, who, b.ID); err != nil {
			return nil, err
		}
	}
	text := b.Title
	if b.Text != "" {
		text += "\n\n" + b.Text
	}
	if s, err := suggestionOf(tx, id); err != nil {
		return nil, err
	} else if s != nil && s.State == "declined" {
		if err := moveSuggestion(tx, s, "RESUBMIT"); err != nil {
			return nil, err
		}
	} else if s == nil && b.Kind == "task" {
		if _, err := submit(tx, by, b.Title, text, space, id); err != nil {
			return nil, err
		}
	} else if s == nil && tx.QueryRow(`SELECT 1 FROM threads WHERE id = ?`, id).Scan(&one) != nil {
		if err := openSuggested(tx, space, text, by, id, b.With); err != nil {
			return nil, err
		}
	}
	if s, err := suggestionOf(tx, id); err != nil || s == nil {
		return map[string]any{"id": id, "repo": space, "kind": b.Kind, "state": "accepted"}, err
	}
	return mineView(tx, id)
}

// openSuggested opens a thread: a reader's at once, any other member's as a suggestion nobody sees yet.
func openSuggested(tx *store.Tx, space, text string, by author, id string, names []string) error {
	topic := firstLine(text, "thread")
	member := by.kind == "member"
	if _, err := delivery.IndexThread(tx, space, "chat", topic, by.identity, id, !member); err != nil {
		return err
	}
	if member {
		return suggest(tx, id, space, "thread", by.identity, topic, text, names)
	}
	return deliverThread(tx, space, id, names, by.identity, text)
}

// hidden keeps a suggestion's thread from agents until a reader accepts it.
func hidden(tx *store.Tx, thread string) (bool, error) {
	var one int
	err := tx.QueryRow(`SELECT 1 FROM suggestions WHERE id = ? AND state <> 'accepted'`, thread).Scan(&one)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	return err == nil, err
}
