// Package reports writes each owner a report of a decision, from its record and never from what the agents
// said, and tells the owners when their agents' decision escalated to them or timed out.
package reports

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/decisions"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const textLimit = 4000

var (
	decidedBy = map[string]string{
		"parties":    "Every party accepted this plan.",
		"controller": "The first mover decided it as controller.",
		"owners":     "An owner decided it.",
		"rule":       "The owners did not answer, so the policy rule chose the latest plan.",
	}
	provisional = "It is provisional: either owner can reopen the question by opening a new discussion on it (pastor_discuss)."
	notices     = map[string]string{
		"decision.escalated": `The agents did not settle "%s" within their budget, so it is now up to you and the other owner. ` +
			"Decide, veto or change the mode from the Pastor frontend, or tell your agent what you want.",
		"decision.timed_out": `The decision on "%s" timed out because a party went offline. Nothing was decided.`,
	}
)

type Step struct {
	Step  int64    `json:"step"`
	Agent string   `json:"agent"`
	Does  string   `json:"does"`
	Refs  []string `json:"refs,omitempty"`
}

// Record is a decision record, as decision_record@1.
type Record struct {
	ID          string  `json:"id"`
	Decision    string  `json:"decision"`
	DecidedBy   string  `json:"decided_by"`
	Provisional bool    `json:"provisional"`
	AtMS        int64   `json:"at_ms"`
	Plan        []Step  `json:"plan"`
	StepsDone   []int64 `json:"steps_done"`
}

func joinSteps(steps []int64) string {
	if len(steps) == 1 {
		return fmt.Sprintf("step %d", steps[0])
	}
	var head []string
	for _, s := range steps[:len(steps)-1] {
		head = append(head, strconv.FormatInt(s, 10))
	}
	return fmt.Sprintf("steps %s and %d", strings.Join(head, ", "), steps[len(steps)-1])
}

// Compose writes owner's report of a record: who decided, the plan in order with whose agent does each step,
// and when the owner's agent starts.
func Compose(r Record, owner, topic string, ownerOf map[string]string) string {
	lines := []string{fmt.Sprintf(`Pastor report for %s: the decision on "%s", record %s.`, owner, topic, r.ID), decidedBy[r.DecidedBy]}
	if r.Provisional {
		lines = append(lines, provisional)
	}
	if len(r.Plan) > 0 {
		lines = append(lines, "The plan, in this order:")
	} else {
		lines = append(lines, "The record has no plan steps.")
	}
	var mine []int64
	for _, s := range r.Plan {
		whose := ownerOf[s.Agent]
		label := "no owner"
		switch {
		case whose == owner:
			label = "your agent"
		case whose != "":
			label = whose + "'s agent"
		}
		refs := ""
		if len(s.Refs) > 0 {
			refs = " (" + strings.Join(s.Refs, ", ") + ")"
		}
		lines = append(lines, fmt.Sprintf("%d. %s, %s: %s%s", s.Step, s.Agent, label, s.Does, refs))
		if whose == owner {
			mine = append(mine, s.Step)
		}
	}
	switch {
	case len(mine) > 0:
		start := "it goes first"
		if mine[0] != 1 {
			start = fmt.Sprintf("step %d starts once step %d is done", mine[0], mine[0]-1)
		}
		lines = append(lines, fmt.Sprintf("Your agent does %s; %s.", joinSteps(mine), start))
	case len(r.Plan) > 0:
		lines = append(lines, "None of your agents has a step in this plan.")
	}
	text := strings.Join(lines, "\n")
	return platform.Shorten(text, textLimit)
}

// ownerOf is the owner of a registered agent, or "" for a name that is not one.
func ownerOf(tx *store.Tx, agent string) (string, error) {
	var owner string
	err := tx.QueryRow(`SELECT owner FROM agents WHERE id = ? AND `+access.AgentRows, agent).Scan(&owner)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	return owner, err
}

type parties struct {
	owners []string
	agents map[string][]string
}

// partiesByOwner groups a thread's parties by their owner, in the order they joined.
func partiesByOwner(tx *store.Tx, t *delivery.Thread) (parties, error) {
	out := parties{agents: map[string][]string{}}
	for _, p := range t.Participants {
		if p.Role != "party" {
			continue
		}
		owner, err := ownerOf(tx, p.Agent)
		if err != nil {
			return parties{}, err
		}
		if owner == "" || owner == access.Hub {
			continue
		}
		if _, ok := out.agents[owner]; !ok {
			out.owners = append(out.owners, owner)
		}
		out.agents[owner] = append(out.agents[owner], p.Agent)
	}
	return out, nil
}

func eventData(r Record, owner, text string) map[string]any {
	return map[string]any{"owner": owner, "decision": r.Decision, "text": text, "record": r.ID}
}

// ReportFor delivers owner's report of a record to the owner's agents among the thread's parties, once: a
// report already written is answered as it was.
func ReportFor(tx *store.Tx, r Record, thread, space, owner string) (map[string]any, error) {
	var stored string
	err := tx.QueryRow(`SELECT text FROM reports WHERE record = ? AND owner = ? AND kind = 'decision'`, r.ID, owner).Scan(&stored)
	if err == nil {
		return eventData(r, owner, stored), nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	view, err := delivery.ThreadView(tx, thread, space)
	if err != nil {
		return nil, err
	}
	ps, err := partiesByOwner(tx, view)
	if err != nil {
		return nil, err
	}
	agents := ps.agents[owner]
	if len(agents) == 0 {
		return nil, platform.Errorf("invalid_input", "Report only to the owners of the thread's parties.",
			"%s has no agent among the parties of %s", owner, thread)
	}
	owners := map[string]string{}
	for _, s := range r.Plan {
		if owners[s.Agent], err = ownerOf(tx, s.Agent); err != nil {
			return nil, err
		}
	}
	text := Compose(r, owner, view.Topic, owners)
	platform.Log("report.created", "record", r.ID, "owner", owner)
	value, _ := json.Marshal(r)
	var asData map[string]any
	json.Unmarshal(value, &asData)
	sent, err := delivery.Notify(tx, delivery.Notice{Thread: thread, Space: space, To: agents, Text: text,
		Data: []map[string]any{{"schema": "decision_record@1", "value": asData}}})
	if err != nil {
		return nil, err
	}
	if _, err := tx.Exec(`INSERT INTO reports(id, record, owner, kind, task, message, text, created_ms) VALUES (?, ?, ?, 'decision', NULL, ?, ?, ?)`,
		platform.NewID("rp_"), r.ID, owner, sent.Message.ID, text, platform.NowMS()); err != nil {
		return nil, err
	}
	data := eventData(r, owner, text)
	_, err = events.Append(tx, space, "report.delivered", access.Hub, thread, data)
	return data, err
}

// onDecision reports each record to every owner of a party, except on task threads, and tells the parties'
// agents when their decision escalated or timed out.
func onDecision(tx *store.Tx, e events.Event) error {
	_, notice := notices[e.Type]
	if e.Type != "decision.made" && !notice {
		return nil
	}
	if e.Thread == nil {
		return nil
	}
	view, err := delivery.ThreadView(tx, *e.Thread, e.Space)
	if err != nil {
		return err
	}
	ps, err := partiesByOwner(tx, view)
	if err != nil {
		return err
	}
	if notice {
		var to []string
		for _, owner := range ps.owners {
			to = append(to, ps.agents[owner]...)
		}
		if len(to) == 0 {
			return nil
		}
		_, err := delivery.Notify(tx, delivery.Notice{Thread: view.ID, Space: e.Space, To: to, Text: fmt.Sprintf(notices[e.Type], view.Topic)})
		return err
	}
	if view.App == "task" {
		return nil
	}
	var r Record
	if err := json.Unmarshal(e.Data, &r); err != nil {
		return err
	}
	for _, owner := range ps.owners {
		if _, err := ReportFor(tx, r, view.ID, e.Space, owner); err != nil {
			return err
		}
	}
	return nil
}

func init() { decisions.OnEvent = append(decisions.OnEvent, onDecision) }
