// Package conflicts is the hub component for coordinations and the conflict ladder: when an intent is denied,
// the agents of both tasks settle the overlap apart, on a shared shape, or up the ladder from the task owner's
// call to a debate and, once, to their owners.
package conflicts

import (
	"cmp"
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/decisions"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/intents"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/regions"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	coordSchema    = "pastor.coordination@1"
	decisionSchema = "pastor.decision@1"
	columns        = "id, space, task, file, region, holder_task, holder_agent, requester_task, requester_agent, parties, phase, outcome, decider, owner_call, summary, rounds, max_rounds, argued, plans, humans_asked, same_task, resolutions, debate_deadline_ms, owners_asked_ms, opened_ms, updated_ms"
)

var coordination = chart.Load("coordination")

type coord struct {
	ID, Space, Task, File, Region, HolderTask, HolderAgent, RequesterTask, RequesterAgent string
	Parties, Argued                                                                       []string
	Phase, Decider                                                                        string
	Outcome, OwnerCall, Summary                                                           *string
	Rounds, MaxRounds, Resolutions                                                        int
	Plans                                                                                 map[string]string
	HumansAsked, SameTask                                                                 bool
	DebateDeadlineMS, OwnersAskedMS                                                       *int64
	OpenedMS, UpdatedMS                                                                   int64
}

func (c *coord) view() map[string]any {
	return map[string]any{"id": c.ID, "space": c.Space, "task": c.Task, "file": c.File, "region": c.Region,
		"holder_task": c.HolderTask, "holder_agent": c.HolderAgent, "requester_task": c.RequesterTask,
		"requester_agent": c.RequesterAgent, "parties": c.Parties, "phase": c.Phase, "outcome": c.Outcome, "decider": c.Decider,
		"owner_call": c.OwnerCall, "summary": c.Summary, "rounds": c.Rounds, "max_rounds": c.MaxRounds, "argued": c.Argued,
		"plans": c.Plans, "humans_asked": c.HumansAsked, "same_task": c.SameTask, "resolutions": c.Resolutions,
		"debate_deadline_ms": c.DebateDeadlineMS, "owners_asked_ms": c.OwnersAskedMS, "opened_ms": c.OpenedMS,
		"updated_ms": c.UpdatedMS}
}

func (c *coord) label() string { return regions.Label(c.File, c.Region) }

func scanCoord(row store.Scanner) (*coord, error) {
	c := &coord{}
	var parties, argued, plans string
	if err := row.Scan(&c.ID, &c.Space, &c.Task, &c.File, &c.Region, &c.HolderTask, &c.HolderAgent, &c.RequesterTask,
		&c.RequesterAgent, &parties, &c.Phase, &c.Outcome, &c.Decider, &c.OwnerCall, &c.Summary, &c.Rounds, &c.MaxRounds,
		&argued, &plans, &c.HumansAsked, &c.SameTask, &c.Resolutions, &c.DebateDeadlineMS, &c.OwnersAskedMS, &c.OpenedMS,
		&c.UpdatedMS); err != nil {
		return nil, err
	}
	json.Unmarshal([]byte(parties), &c.Parties)
	json.Unmarshal([]byte(argued), &c.Argued)
	json.Unmarshal([]byte(plans), &c.Plans)
	return c, nil
}

func scanAll(tx *store.Tx, where string, args ...any) ([]*coord, error) {
	return store.Rows(tx, scanCoord, `SELECT `+columns+` FROM coordinations WHERE `+where, args...)
}

func find(tx *store.Tx, id string) (*coord, error) {
	found, err := scanAll(tx, `id = ?`, id)
	if err != nil || len(found) == 0 {
		return nil, err
	}
	return found[0], nil
}

func noCoord(id string) error {
	return platform.Errorf("not_found", "Use a coordination id from GET /v1/coordinations.", "no coordination %s", id)
}

func paretoEnabled() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv("PASTOR_PARETO_ENABLED"))) {
	case "1", "true", "on", "yes":
		return true
	}
	return false
}

// span says how long the owners' silence lasts, as the cards do: 24 h, 30 min, 45 s.
func span(ms int64) string {
	switch {
	case ms > 0 && ms%3_600_000 == 0:
		return fmt.Sprintf("%d h", ms/3_600_000)
	case ms > 0 && ms%60_000 == 0:
		return fmt.Sprintf("%d min", ms/60_000)
	}
	return fmt.Sprintf("%g s", float64(ms)/1000)
}

func maxRounds() int          { return platform.Count("PASTOR_LADDER_ROUNDS", 3) }
func debateDeadlineMS() int64 { return platform.Seconds("PASTOR_LADDER_DEADLINE_S", 600) }
func ownerSilenceMS() int64   { return platform.Seconds("PASTOR_LADDER_OWNER_SILENCE_S", 86400) }

func owners(tx *store.Tx, parties []string) ([]string, error) {
	var out []string
	for _, a := range parties {
		owner := access.OwnerOf(a)
		if slices.Contains(out, owner) {
			continue
		}
		member, err := access.IsMember(tx, owner)
		if err != nil {
			return nil, err
		}
		if member {
			out = append(out, owner)
		}
	}
	return out, nil
}

func card(tx *store.Tx, c *coord, schema string, to []string, text string) error {
	if len(to) == 0 {
		return nil
	}
	_, err := delivery.Notify(tx, delivery.Notice{Thread: c.Task, Space: c.Space, To: to, Urgency: "normal", Text: text,
		Data: []map[string]any{{"schema": schema, "value": c.view()}}})
	return err
}

func announce(tx *store.Tx, typ, actor string, c *coord, more map[string]any) error {
	data := c.view()
	for k, v := range more {
		data[k] = v
	}
	_, err := events.Append(tx, c.Space, typ, actor, c.Task, data)
	return err
}

func move(tx *store.Tx, c *coord, event, actor, eventType string, changes map[string]any) (*coord, error) {
	if coordination.IsFinal(c.Phase) {
		return nil, platform.Errorf("invalid_state", "A settled coordination cannot move again.", "coordination %s is already settled", c.ID)
	}
	to, ok := coordination.Next(c.Phase, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Read the coordination state first.",
			"coordination %s in %s cannot take %s", c.ID, c.Phase, strings.ToLower(event))
	}
	if to == "pareto" && !paretoEnabled() {
		return nil, platform.Errorf("invalid_state", "Escalation goes to the owners while Pareto is off.", "Pareto is turned off")
	}
	coordination.Take(c.Phase, event)
	sets := map[string]any{"phase": to, "updated_ms": platform.NowMS()}
	for k, v := range changes {
		sets[k] = v
	}
	if coordination.IsFinal(to) {
		sets["resolutions"] = c.Resolutions + 1
	}
	after, err := scanCoord(tx.Update("coordinations", sets, `id = ? AND phase = ? RETURNING `+columns, c.ID, c.Phase))
	if err != nil {
		return nil, err
	}
	platform.Log(eventType, "coordination", after.ID, "task", after.Task, "phase", after.Phase)
	return after, announce(tx, eventType, actor, after, nil)
}

// openFromDenial opens the coordination of an overlap on the holder's task, or joins the requester to the open
// one on an overlapping region, in the transaction that denied the intent.
func openFromDenial(tx *store.Tx, d intents.Denial) (string, error) {
	open, err := scanAll(tx, `space = ? AND task = ? AND file = ? AND phase != 'settled' ORDER BY opened_ms, id`,
		d.Space, d.HolderTask, d.File)
	if err != nil {
		return "", err
	}
	for _, c := range open {
		if !regions.Overlaps(c.Region, d.Region) {
			continue
		}
		if !slices.Contains(c.Parties, d.RequesterAgent) {
			parties, _ := json.Marshal(append(c.Parties, d.RequesterAgent))
			if _, err := tx.Exec(`UPDATE coordinations SET parties = ?, updated_ms = ? WHERE id = ?`, string(parties),
				platform.NowMS(), c.ID); err != nil {
				return "", err
			}
			if c, err = find(tx, c.ID); err != nil {
				return "", err
			}
			if err := announce(tx, "coord.joined", d.RequesterAgent, c, nil); err != nil {
				return "", err
			}
			platform.Log("coord.joined", "coordination", c.ID, "task", c.Task, "agent", d.RequesterAgent)
			if err := overlapCard(tx, c); err != nil {
				return "", err
			}
		}
		return c.ID, nil
	}
	rounds := maxRounds()
	id, now := platform.NewID("c_"), platform.NowMS()
	same := d.RequesterTask == d.HolderTask
	parties := []string{d.HolderAgent}
	if d.RequesterAgent != d.HolderAgent {
		parties = append(parties, d.RequesterAgent)
	}
	listed, _ := json.Marshal(parties)
	if _, err := tx.Exec(`INSERT INTO coordinations(`+columns+`) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'none',
		NULL, NULL, 0, ?, '[]', '{}', 0, ?, 0, NULL, NULL, ?, ?)`, id, d.Space, d.HolderTask, d.File, d.Region, d.HolderTask,
		d.HolderAgent, d.RequesterTask, d.RequesterAgent, string(listed), coordination.Initial, rounds, same, now, now); err != nil {
		return "", err
	}
	c, err := find(tx, id)
	if err != nil {
		return "", err
	}
	if err := announce(tx, "intent.overlap", d.RequesterAgent, c, nil); err != nil {
		return "", err
	}
	if err := announce(tx, "coord.opened", access.Hub, c, nil); err != nil {
		return "", err
	}
	platform.Log("coord.opened", "coordination", id, "task", d.HolderTask, "file", d.File, "region", d.Region, "same_task", same)
	if !same {
		return id, overlapCard(tx, c)
	}
	summary := d.Note
	if summary == "" {
		summary = fmt.Sprintf("Same-task overlap on %s: controller %s decides.", c.label(), d.HolderAgent)
	}
	if c, err = move(tx, c, "SAME_TASK", d.HolderAgent, "ladder.settled", map[string]any{"outcome": "owner_call",
		"decider": d.HolderAgent, "summary": summary}); err != nil {
		return "", err
	}
	return id, card(tx, c, decisionSchema, c.Parties, fmt.Sprintf("Same-task overlap on %s in task %s: controller %s decides without debate.",
		c.label(), c.Task, c.HolderAgent))
}

func overlapCard(tx *store.Tx, c *coord) error {
	return card(tx, c, coordSchema, c.Parties, fmt.Sprintf("Overlap on %s in task %s: %s holds it; parties %s. Share plans to "+
		"proceed apart, agree a shared shape, or escalate to the conflict ladder.", c.label(), c.Task, c.HolderAgent,
		strings.Join(c.Parties, ", ")))
}

// escalateDebate ends a debate that ran out of rounds or time: to the Pareto judge when it is on, else to the owners, once.
func escalateDebate(tx *store.Tx, c *coord, actor string) (*coord, error) {
	if paretoEnabled() {
		after, err := move(tx, c, "DEADLINE_PARETO", actor, "ladder.pareto", map[string]any{"decider": "judge"})
		if err != nil {
			return nil, err
		}
		return after, card(tx, after, decisionSchema, after.Parties, fmt.Sprintf("Debate on %s reached its limit; Pareto judge is "+
			"enabled and will score the candidates.", after.label()))
	}
	after, err := move(tx, c, "DEADLINE_OWNERS", actor, "ladder.owners_asked", map[string]any{"decider": "owners",
		"humans_asked": 1, "owners_asked_ms": platform.NowMS()})
	if err != nil {
		return nil, err
	}
	people, err := owners(tx, after.Parties)
	if err != nil {
		return nil, err
	}
	return after, card(tx, after, decisionSchema, people, fmt.Sprintf("Agents could not settle the clash on %s in task %s after %d "+
		"debate rounds. Override with POST /v1/decisions/%s/override, or silence for %s leaves %s's call standing.",
		after.label(), after.Task, after.Rounds, after.ID, span(ownerSilenceMS()), after.HolderAgent))
}

func phaseOnly(c *coord, want, action string) error {
	if c.Phase != want {
		return platform.Errorf("invalid_state", "Read the coordination state first.", "%s is only valid in %s, not %s", action, want, c.Phase)
	}
	return nil
}

func act(tx *store.Tx, caller *access.Caller, id, action, text string) (map[string]any, error) {
	c, err := find(tx, id)
	if err != nil {
		return nil, err
	}
	if c == nil {
		return nil, noCoord(id)
	}
	if !slices.Contains(c.Parties, caller.Agent) && action != "judge_pick" {
		return nil, platform.Errorf("forbidden", "Only participating agents act in a coordination.",
			"%s is not a party to coordination %s", caller.Agent, id)
	}
	if coordination.IsFinal(c.Phase) {
		return nil, platform.Errorf("invalid_state", "A settled coordination takes no more actions.", "coordination %s is already settled", id)
	}
	settled := func(event, eventType string, changes map[string]any, schema, message string) (map[string]any, error) {
		after, err := move(tx, c, event, caller.Agent, eventType, changes)
		if err != nil {
			return nil, err
		}
		if err := card(tx, after, schema, c.Parties, message); err != nil {
			return nil, err
		}
		return after.view(), nil
	}
	switch action {
	case "plan":
		if err := phaseOnly(c, "plans", "plan"); err != nil {
			return nil, err
		}
		c.Plans[caller.Agent] = text
		plans, _ := json.Marshal(c.Plans)
		if _, err := tx.Exec(`UPDATE coordinations SET plans = ?, updated_ms = ? WHERE id = ?`, string(plans), platform.NowMS(), id); err != nil {
			return nil, err
		}
		after, err := find(tx, id)
		if err != nil {
			return nil, err
		}
		return after.view(), announce(tx, "coord.plans", caller.Agent, after, map[string]any{"plan_by": caller.Agent, "plan": text})
	case "apart":
		summary := cmp.Or(text, "Different regions; proceed apart.")
		return settled("APART", "coord.apart", map[string]any{"outcome": "apart", "decider": caller.Agent, "summary": summary},
			coordSchema, fmt.Sprintf("Settled apart on %s: %s", c.label(), summary))
	case "shape":
		summary := cmp.Or(text, "Agreed shared shape.")
		return settled("SHAPE", "coord.shape", map[string]any{"outcome": "shared_shape", "decider": "both", "summary": summary},
			coordSchema, fmt.Sprintf("Agreed shared shape on %s: %s", c.label(), summary))
	case "clash":
		return settled("CLASH", "coord.clash", map[string]any{"decider": c.HolderAgent}, decisionSchema,
			fmt.Sprintf("Plans clash on %s. Task owner %s decides first.", c.label(), c.HolderAgent))
	case "owner_call":
		if err := phaseOnly(c, "owner_decides", "owner_call"); err != nil {
			return nil, err
		}
		if caller.Agent != c.HolderAgent {
			return nil, platform.Errorf("forbidden", "Wait for the holder's call, then accept or contest it.",
				"only task holder %s makes the owner call", c.HolderAgent)
		}
		if _, err := tx.Exec(`UPDATE coordinations SET owner_call = ?, updated_ms = ? WHERE id = ?`, text, platform.NowMS(), id); err != nil {
			return nil, err
		}
		after, err := find(tx, id)
		if err != nil {
			return nil, err
		}
		if err := announce(tx, "ladder.owner_call", caller.Agent, after, nil); err != nil {
			return nil, err
		}
		return after.view(), card(tx, after, decisionSchema, c.Parties, fmt.Sprintf("Owner call by %s on %s: %s", caller.Agent, c.label(), text))
	case "accept", "contest":
		if err := phaseOnly(c, "owner_decides", action); err != nil {
			return nil, err
		}
		if caller.Agent == c.HolderAgent {
			if action == "accept" {
				return nil, platform.Errorf("forbidden", "Wait for another party's answer.", "the non-holder party accepts or contests the owner call")
			}
			return nil, platform.Errorf("forbidden", "Wait for another party's answer.", "the holder cannot contest its own call")
		}
		if action == "accept" {
			summary := cmp.Or(text, cmp.Or(platform.Deref(c.OwnerCall), "Owner's call accepted."))
			return settled("ACCEPT", "ladder.settled", map[string]any{"outcome": "owner_call", "decider": c.HolderAgent, "summary": summary},
				decisionSchema, fmt.Sprintf("Settled: %s's call stands (%s).", c.HolderAgent, summary))
		}
		due := debateDeadlineMS()
		return settled("CONTEST", "ladder.debate", map[string]any{"decider": "both", "rounds": 0, "argued": "[]",
			"debate_deadline_ms": platform.NowMS() + due}, decisionSchema,
			fmt.Sprintf("%s contested the owner call (%s). Debate open: up to %d rounds.", caller.Agent, cmp.Or(text, "objection"), c.MaxRounds))
	case "argue":
		if err := phaseOnly(c, "debate", "argue"); err != nil {
			return nil, err
		}
		if slices.Contains(c.Argued, caller.Agent) {
			return nil, platform.Errorf("invalid_state", "Wait for the other party to reply in this round.",
				"%s already argued in round %d", caller.Agent, c.Rounds+1)
		}
		argued, rounds := append(c.Argued, caller.Agent), c.Rounds
		everyone := true
		for _, p := range c.Parties {
			everyone = everyone && slices.Contains(argued, p)
		}
		if everyone {
			argued, rounds = []string{}, rounds+1
		}
		listed, _ := json.Marshal(argued)
		if _, err := tx.Exec(`UPDATE coordinations SET rounds = ?, argued = ?, updated_ms = ? WHERE id = ?`, rounds, string(listed),
			platform.NowMS(), id); err != nil {
			return nil, err
		}
		after, err := find(tx, id)
		if err != nil {
			return nil, err
		}
		if err := announce(tx, "ladder.reply", caller.Agent, after, map[string]any{"text": text}); err != nil {
			return nil, err
		}
		if after.Rounds >= after.MaxRounds {
			if after, err = escalateDebate(tx, after, access.Hub); err != nil {
				return nil, err
			}
		}
		return after.view(), nil
	case "agree":
		if err := phaseOnly(c, "debate", "agree"); err != nil {
			return nil, err
		}
		summary := cmp.Or(text, "Debate agreement reached.")
		return settled("AGREE", "ladder.settled", map[string]any{"outcome": "debate_agreed", "decider": "both", "summary": summary},
			decisionSchema, fmt.Sprintf("Debate settled on %s: %s", c.label(), summary))
	case "judge_pick":
		if !paretoEnabled() || c.Phase != "pareto" {
			return nil, platform.Errorf("invalid_state", "Read the coordination state first.", "judge_pick is only valid in pareto phase with Pareto enabled")
		}
		summary := cmp.Or(text, "Pareto judge picked the leader.")
		return settled("JUDGE_PICK", "ladder.settled", map[string]any{"outcome": "pareto_picked", "decider": "judge", "summary": summary},
			decisionSchema, fmt.Sprintf("Pareto judge picked on %s: %s", c.label(), summary))
	}
	return nil, platform.Errorf("invalid_input", "Send one of the acts in coord_act@1.", "unknown coordination act '%s'", action)
}

// override is an owner of a party settling a coordination, or deciding a decision of the same id.
func override(tx *store.Tx, caller *access.Caller, id, choice, reason string) (any, error) {
	c, err := find(tx, id)
	if err != nil {
		return nil, err
	}
	if c == nil {
		space, err := decisions.SpaceOf(tx, id)
		if err != nil {
			return nil, err
		}
		if space == "" {
			return nil, noCoord(id)
		}
		return decisions.OwnerChoice(tx, caller.Owner, id, space, choice, nil)
	}
	people, err := owners(tx, c.Parties)
	if err != nil {
		return nil, err
	}
	if !slices.Contains(people, caller.Owner) {
		return nil, platform.Errorf("forbidden", "Only an owner of one of the participating agents may override.",
			"%s is not an owner of any party in %s", caller.Owner, id)
	}
	event := "OVERRIDE"
	if c.Phase == "owners_asked" {
		event = "OWNERS_DECIDE"
	}
	summary := choice
	if reason != "" {
		summary += " (" + reason + ")"
	}
	after, err := move(tx, c, event, caller.Owner, "ladder.settled", map[string]any{"outcome": "owners_decided",
		"decider": caller.Owner, "summary": summary})
	if err != nil {
		return nil, err
	}
	if err := announce(tx, "decision.override", caller.Owner, after, map[string]any{"choice": choice, "reason": reason}); err != nil {
		return nil, err
	}
	return after.view(), card(tx, after, decisionSchema, after.Parties, fmt.Sprintf("Owner %s decided on %s: %s", caller.Owner, after.label(), summary))
}

// tick ends debates past their deadline and, after the owners' silence, leaves the task owner's call standing.
func tick(db *store.DB) error {
	silence := ownerSilenceMS()
	return db.Write(func(tx *store.Tx) error {
		now := platform.NowMS()
		debates, err := scanAll(tx, `phase = 'debate' AND debate_deadline_ms IS NOT NULL AND debate_deadline_ms <= ?
			ORDER BY debate_deadline_ms, id`, now)
		if err != nil {
			return err
		}
		for _, c := range debates {
			if _, err := escalateDebate(tx, c, access.Hub); err != nil {
				return err
			}
		}
		silent, err := scanAll(tx, `phase = 'owners_asked' AND owners_asked_ms IS NOT NULL AND owners_asked_ms <= ?
			ORDER BY owners_asked_ms, id`, now-silence)
		if err != nil {
			return err
		}
		for _, c := range silent {
			summary := cmp.Or(platform.Deref(c.OwnerCall), fmt.Sprintf("Owners silent for %s; %s's call stands.", span(silence), c.HolderAgent))
			after, err := move(tx, c, "SILENT_24H", access.Hub, "ladder.settled", map[string]any{"outcome": "owner_call_silent",
				"decider": c.HolderAgent, "summary": summary})
			if err != nil {
				return err
			}
			if err := card(tx, after, decisionSchema, after.Parties, fmt.Sprintf("Owners were silent for %s; %s's call stands on %s.",
				span(silence), after.HolderAgent, after.label())); err != nil {
				return err
			}
		}
		return nil
	})
}

func init() { intents.OnDenied = append(intents.OnDenied, openFromDenial) }

func Register(h *hub.Hub) {
	all := []string{"owner", "agent", "hosted", "frontend"}
	byCoord := hub.ByRow(`SELECT space FROM coordinations WHERE id = ?`, hub.Param("id"), noCoord)
	h.Add("conflicts",
		hub.Route{Method: "GET", Path: "/v1/coordinations", Roles: all, Scope: hub.Named(hub.Param("repo")),
			Handle: func(ctx *hub.Ctx) (any, error) {
				out := []map[string]any{}
				err := ctx.DB.Read(func(tx *store.Tx) error {
					where, args := `space = ?`, []any{ctx.Repo}
					if task := ctx.Query["task"]; task != "" {
						where, args = where+` AND task = ?`, append(args, task)
					}
					found, err := scanAll(tx, where+` ORDER BY opened_ms, id`, args...)
					for _, c := range found {
						out = append(out, c.view())
					}
					return err
				})
				return out, err
			}},
		hub.Route{Method: "GET", Path: "/v1/coordinations/{id}", Roles: all, Scope: byCoord,
			Handle: func(ctx *hub.Ctx) (any, error) {
				var out map[string]any
				err := ctx.DB.Read(func(tx *store.Tx) error {
					c, err := find(tx, ctx.Query["id"])
					if err == nil && c == nil {
						err = noCoord(ctx.Query["id"])
					}
					if err == nil {
						out = c.view()
					}
					return err
				})
				return out, err
			}},
		hub.Route{Method: "POST", Path: "/v1/coordinations/{id}/act", Roles: []string{"agent", "hosted"}, Scope: byCoord,
			Schema: "coord_act@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Act, Text string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return act(tx, ctx.Caller, ctx.Query["id"], b.Act, b.Text) })
			}},
		hub.Route{Method: "POST", Path: "/v1/decisions/{id}/override", Roles: []string{"owner", "frontend"}, Scope: hub.ByRow(`SELECT space FROM coordinations WHERE id = ?1
			UNION ALL SELECT t.space FROM decisions d JOIN threads t ON t.id = d.thread WHERE d.id = ?1`, hub.Param("id"), noCoord),
			Schema: "decision_override@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Choice, Reason, By string }
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(b.By); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (any, error) {
					return override(tx, ctx.Caller, ctx.Query["id"], b.Choice, b.Reason)
				})
			}},
	)
	h.AddTick(hub.Tick{Name: "conflicts.ladder", Run: tick})
}
