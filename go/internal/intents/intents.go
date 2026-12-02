// Package intents is the hub component for file intents: one task's hold on a region of a file, from the edit
// until its change is on origin/main, so every agent edits one main branch without worktrees.
package intents

import (
	"fmt"
	"maps"
	"regexp"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/regions"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

const (
	columns     = "id, space, file, region, task, holder, note, state, landed_commit, since_ms, updated_ms"
	liveStates  = "'held', 'parked'"
	landedShown = 10
	labelMax    = 256
)

var (
	intent = chart.Load("intent")
	// The most regions one task holds, and takes in a minute; tests lower them.
	taskRegions          = 500
	taskRegionsPerMinute = 200
	commit               = regexp.MustCompile(`^[0-9a-f]{40}([0-9a-f]{24})?$`)
	eventOf              = map[string]string{"ON_MAIN": "intent.released", "CONTROLLER_STOPPED": "intent.parked",
		"NEXT_CONTROLLER": "intent.moved", "PARK_DEADLINE": "intent.freed", "TASK_ENDED": "intent.freed"}
	waiting = map[string]string{"blocked": "for a person's answer", "ready": "for an agent to claim it"}
)

type row struct {
	ID, Space, File, Region, Task, Holder, Note, State string
	LandedCommit                                       *string
	SinceMS, UpdatedMS                                 int64
}

func (r *row) view() map[string]any {
	return map[string]any{"file": r.File, "region": r.Region, "holder": r.Holder, "task": r.Task, "state": r.State,
		"note": r.Note, "since_ms": r.SinceMS}
}

func (r *row) holder() map[string]any {
	return map[string]any{"task": r.Task, "agent": r.Holder, "note": r.Note, "file": r.File, "region": r.Region, "state": r.State}
}

func scanRow(found store.Scanner) (*row, error) {
	r := &row{}
	return r, found.Scan(&r.ID, &r.Space, &r.File, &r.Region, &r.Task, &r.Holder, &r.Note, &r.State, &r.LandedCommit,
		&r.SinceMS, &r.UpdatedMS)
}

func rows(tx *store.Tx, where string, args ...any) ([]*row, error) {
	return store.Rows(tx, scanRow, `SELECT `+columns+` FROM intents WHERE `+where, args...)
}

type wanted struct{ file, region string }

type edit struct {
	File    string   `json:"file"`
	Regions []string `json:"regions"`
}

func wants(edits []edit) ([]wanted, error) {
	var out []wanted
	seen := map[wanted]bool{}
	for _, e := range edits {
		if !regions.IsFile(e.File) {
			return nil, platform.Errorf("invalid_input", "Name the file by its path from the repository's top folder, with / between parts.",
				"$.edits: '%s' is not a path inside the repository", e.File)
		}
		for _, region := range e.Regions {
			if !regions.IsRegion(region) {
				return nil, platform.Errorf("invalid_input", "A region is * for the whole file, <module> for code outside any function or class, or a symbol such as deliver or Cart.total.",
					"$.edits: '%s' is not a region", region)
			}
			if w := (wanted{e.File, region}); !seen[w] {
				seen[w] = true
				out = append(out, w)
			}
		}
	}
	return out, nil
}

func liveIn(tx *store.Tx, space string, want []wanted) ([]*row, error) {
	files := map[string]bool{}
	var args []any
	for _, w := range want {
		if !files[w.file] {
			files[w.file] = true
			args = append(args, w.file)
		}
	}
	return rows(tx, `space = ? AND file IN (`+store.Placeholders(len(args))+`) AND state IN (`+liveStates+`) ORDER BY since_ms, id`,
		append([]any{space}, args...)...)
}

type clash struct {
	file, region string
	held         *row
}

func clashes(live []*row, want []wanted, mine map[string]bool) []clash {
	var out []clash
	for _, w := range want {
		for _, r := range live {
			if r.File == w.file && !mine[r.Task] && regions.Overlaps(r.Region, w.region) {
				out = append(out, clash{w.file, w.region, r})
			}
		}
	}
	return out
}

func move(tx *store.Tx, r *row, event, actor string, changes map[string]any) error {
	to, err := intent.Move(r.State, event)
	if err != nil {
		return err
	}
	sets := map[string]any{"state": to, "updated_ms": platform.NowMS()}
	maps.Copy(sets, changes)
	after, err := scanRow(tx.Update("intents", sets, `id = ? AND state = ? RETURNING `+columns, r.ID, r.State))
	if err != nil {
		return err
	}
	data := after.view()
	data["commit"] = after.LandedCommit
	_, err = events.Append(tx, after.Space, eventOf[event], actor, after.Task, data)
	platform.Log(eventOf[event], "task", after.Task, "file", after.File, "region", after.Region)
	return err
}

func movedTo(t *tasks.Task, agent string) string {
	if who := t.Who(); who != agent {
		return who
	}
	return ""
}

func lost(t *tasks.Task, agent string) error {
	if who := movedTo(t, agent); who != "" {
		return platform.Errorf("task_moved", "Stop editing and pushing for that task: its regions belong to its new controller. Claim or resume a task before you edit again.",
			"task %s moved to %s", t.ID, who)
	}
	return platform.Errorf("claim_lost", "Resume it if you paused it, or claim a ready task, before you edit.",
		"task %s is %s, so %s does not control it now", t.ID, t.State, agent)
}

func controlled(tx *store.Tx, c *access.Caller, id, claim string) (*tasks.Task, error) {
	t, err := tasks.Get(tx, id)
	if err != nil {
		return nil, err
	}
	if !t.Holds(c.Agent, claim) {
		return nil, lost(t, c.Agent)
	}
	return t, nil
}

// Denial is an intent refused because another task holds an overlapping region.
type Denial struct {
	Space, HolderTask, HolderAgent, RequesterTask, RequesterAgent, File, Region, Note string
}

// OnDenied coordinates the agents of an overlap and answers the coordination's id; the conflicts layer adds
// to it in its init.
var OnDenied []func(tx *store.Tx, d Denial) (string, error)

// tellTheHolder tells the holder's person, once, that an agent waits for a region their paused task parked:
// their agent is gone, so no agent can settle this overlap.
func tellTheHolder(tx *store.Tx, c *access.Caller, held *row, label string) (bool, error) {
	owner := access.OwnerOf(held.Holder)
	member, err := access.IsMember(tx, owner)
	if err != nil || !member {
		return false, err
	}
	text := fmt.Sprintf("%s wants %s, which your paused task %s \"%s\" still holds. Resume it and push its change to "+
		"origin/main, or cancel it, to let that agent in.", c.Agent, label, held.Task, held.Note)
	var told int
	if err := tx.QueryRow(`SELECT count(*) FROM messages WHERE thread = ? AND sender = ?
		AND json_extract(body, '$.text') = ?`, held.Task, access.Hub, text).Scan(&told); err != nil {
		return false, err
	}
	if told > 0 {
		return true, nil
	}
	_, err = delivery.Notify(tx, delivery.Notice{Thread: held.Task, Space: held.Space, To: []string{owner},
		Urgency: "normal", Text: text})
	return err == nil, err
}

func deny(tx *store.Tx, c *access.Caller, t *tasks.Task, want []wanted, found []clash) (map[string]any, error) {
	first := found[0]
	held := first.held
	asked, holding := regions.Label(first.file, first.region), regions.Label(held.File, held.Region)
	what := asked + " is"
	if asked != holding {
		what = asked + " overlaps " + holding + ","
	}
	reason := fmt.Sprintf("Pastor: %s held by task %s \"%s\" (%s) until its change is on origin/main. "+
		"Work on another part of the file, or wait and try again later.", what, held.Task, held.Note, held.Holder)
	if held.State == "parked" {
		told, err := tellTheHolder(tx, c, held, asked)
		if err != nil {
			return nil, err
		}
		waiting := ""
		if told {
			waiting = fmt.Sprintf(" Pastor has told %s that you are waiting for it.", access.OwnerOf(held.Holder))
		}
		reason = fmt.Sprintf("Pastor: %s parked on task %s \"%s\" (%s), whose session stopped before its change reached "+
			"origin/main. Pastor frees it when that change lands, or when the task's park time runs out.%s Work on another "+
			"part of the file meanwhile.", what, held.Task, held.Note, held.Holder, waiting)
	}
	var labels []string
	for _, w := range want {
		labels = append(labels, regions.Label(w.file, w.region))
	}
	if _, err := events.Append(tx, t.Space, "intent.denied", c.Agent, held.Task, map[string]any{"file": first.file,
		"region": first.region, "state": "denied", "task": t.ID, "agent": c.Agent, "note": t.Title, "wanted": labels,
		"holder": held.holder()}); err != nil {
		return nil, err
	}
	platform.Log("intent.denied", "task", t.ID, "holder", held.Task, "file", first.file, "region", first.region)
	out := map[string]any{"granted": false, "reason": reason, "holder": held.holder()}
	if held.State == "held" && held.Holder != c.Agent {
		for _, coordinate := range OnDenied {
			id, err := coordinate(tx, Denial{t.Space, held.Task, held.Holder, t.ID, c.Agent, first.file, first.region, t.Title})
			if err != nil {
				return nil, err
			}
			out["coordination"] = id
		}
	}
	return out, nil
}

// landed lists, per file, the newest commits that released a region of it: the checkout must have them first.
func landed(tx *store.Tx, space string, want []wanted) (map[string][]string, error) {
	out := map[string][]string{}
	for _, w := range want {
		if _, done := out[w.file]; done {
			continue
		}
		found, err := tx.Query(`SELECT landed_commit FROM intents WHERE space = ? AND file = ? AND state = 'released'
			GROUP BY landed_commit ORDER BY max(updated_ms) DESC LIMIT ?`, space, w.file, landedShown)
		if err != nil {
			return nil, err
		}
		commits := []string{}
		for found.Next() {
			var c string
			if err := found.Scan(&c); err != nil {
				found.Close()
				return nil, err
			}
			commits = append(commits, c)
		}
		found.Close()
		out[w.file] = commits
	}
	return out, nil
}

func withinLimits(tx *store.Tx, task string, adding int, now int64) error {
	var holding, recent int
	if err := tx.QueryRow(`SELECT count(*) FILTER (WHERE state IN (`+liveStates+`)), count(*) FILTER (WHERE since_ms > ?)
		FROM intents WHERE task = ?`, now-60_000, task).Scan(&holding, &recent); err != nil {
		return err
	}
	if holding+adding > taskRegions {
		return platform.Errorf("invalid_state", "Push the finished parts to main so Pastor releases them, then edit again.",
			"task %s would hold %d parts of files, more than the %d one task may hold", task, holding+adding, taskRegions)
	}
	if recent+adding > taskRegionsPerMinute {
		return platform.Errorf("invalid_state", "Wait a minute, then edit again.",
			"task %s took %d parts of files in the last minute, and %d is the most one task may take in a minute",
			task, recent, taskRegionsPerMinute)
	}
	return nil
}

func request(tx *store.Tx, c *access.Caller, id, claim string, edits []edit) (map[string]any, error) {
	t, err := controlled(tx, c, id, claim)
	if err != nil {
		return nil, err
	}
	want, err := wants(edits)
	if err != nil {
		return nil, err
	}
	live, err := liveIn(tx, t.Space, want)
	if err != nil {
		return nil, err
	}
	if found := clashes(live, want, map[string]bool{t.ID: true}); len(found) > 0 {
		return deny(tx, c, t, want, found)
	}
	have := map[wanted]bool{}
	for _, r := range live {
		if r.Task == t.ID {
			have[wanted{r.File, r.Region}] = true
		}
	}
	var fresh []wanted
	for _, w := range want {
		if !have[w] {
			fresh = append(fresh, w)
		}
	}
	now := platform.NowMS()
	if len(fresh) > 0 {
		if err := withinLimits(tx, t.ID, len(fresh), now); err != nil {
			return nil, err
		}
	}
	for _, w := range fresh {
		r := &row{ID: platform.NewID("i_"), Space: t.Space, File: w.file, Region: w.region, Task: t.ID, Holder: c.Agent,
			Note: t.Title, State: intent.Initial, SinceMS: now, UpdatedMS: now}
		if _, err := tx.Exec(`INSERT INTO intents(`+columns+`) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)`, r.ID, r.Space,
			r.File, r.Region, r.Task, r.Holder, r.Note, r.State, now, now); err != nil {
			return nil, err
		}
		if _, err := events.Append(tx, t.Space, "intent.granted", c.Agent, t.ID, r.view()); err != nil {
			return nil, err
		}
		platform.Log("intent.granted", "task", t.ID, "file", w.file, "region", w.region)
	}
	commits, err := landed(tx, t.Space, want)
	return map[string]any{"granted": true, "landed": commits}, err
}

type claimed struct{ Task, Claim string }

// check lists what in edits another task holds or parked, and what a task the caller once controlled ever held.
func check(tx *store.Tx, c *access.Caller, space string, edits []edit, claims []claimed, former []string) (map[string]any, error) {
	want, err := wants(edits)
	if err != nil {
		return nil, err
	}
	mine := map[string]bool{}
	for _, held := range claims {
		t, err := tasks.Find(tx, held.Task)
		if err != nil {
			return nil, err
		}
		if t == nil || t.Space != space {
			continue
		}
		if t.Holds(c.Agent, held.Claim) {
			mine[t.ID] = true
		} else {
			former = append(former, t.ID)
		}
	}
	live, err := liveIn(tx, space, want)
	if err != nil {
		return nil, err
	}
	blocked := []map[string]any{}
	for _, cl := range clashes(live, want, mine) {
		blocked = append(blocked, map[string]any{"file": cl.file, "region": cl.region, "holder": cl.held.holder()})
	}
	seen := map[string]bool{}
	for _, id := range former {
		if seen[id] {
			continue
		}
		seen[id] = true
		t, err := tasks.Find(tx, id)
		if err != nil {
			return nil, err
		}
		if t == nil || t.Space != space || movedTo(t, c.Agent) == "" {
			continue
		}
		who := movedTo(t, c.Agent)
		worked, err := rows(tx, `task = ? ORDER BY since_ms, id`, id)
		if err != nil {
			return nil, err
		}
		for _, cl := range clashes(worked, want, nil) {
			h := cl.held.holder()
			h["agent"], h["state"] = who, "moved"
			blocked = append(blocked, map[string]any{"file": cl.file, "region": cl.region, "holder": h,
				"moved": fmt.Sprintf("task %s moved to %s", id, who)})
		}
	}
	return map[string]any{"blocked": blocked}, nil
}

type named struct{ File, Region string }

// releasing is the state of intents this caller may release: a live controller releases what its task holds,
// and the agent that paused the task releases what the pause parked, with no claim to show for it.
func releasing(tx *store.Tx, c *access.Caller, id, claim string) (*tasks.Task, string, error) {
	t, err := tasks.Get(tx, id)
	if err != nil {
		return nil, "", err
	}
	switch {
	case t.Holds(c.Agent, claim):
		return t, "held", nil
	case t.Stopped() && platform.Deref(t.PausedBy) == c.Agent:
		return t, "parked", nil
	}
	return nil, "", lost(t, c.Agent)
}

func release(tx *store.Tx, c *access.Caller, id, claim, sha string, intents []named) (map[string]any, error) {
	t, state, err := releasing(tx, c, id, claim)
	if err != nil {
		return nil, err
	}
	if !commit.MatchString(sha) {
		return nil, platform.Errorf("invalid_input", "Send the full hex id of the commit that is on origin/main.",
			"$.commit: '%s' is not a full commit id", sha)
	}
	released := []string{}
	for _, n := range intents {
		found, err := rows(tx, `task = ? AND file = ? AND region = ? AND state = ?`, t.ID, n.File, n.Region, state)
		if err != nil {
			return nil, err
		}
		for _, r := range found {
			if err := move(tx, r, "ON_MAIN", c.Agent, map[string]any{"landed_commit": sha}); err != nil {
				return nil, err
			}
			released = append(released, regions.Label(r.File, r.Region))
		}
	}
	return map[string]any{"released": released}, nil
}

func listed(tx *store.Tx, space, task string) (map[string]any, error) {
	where, args := `space = ? AND state IN (`+liveStates+`)`, []any{space}
	if task != "" {
		where, args = where+` AND task = ?`, append(args, task)
	}
	found, err := rows(tx, where+` ORDER BY file, since_ms, id`, args...)
	if err != nil {
		return nil, err
	}
	out := []map[string]any{}
	for _, r := range found {
		out = append(out, r.view())
	}
	return map[string]any{"intents": out}, nil
}

// follow moves a task's intents with the task: parked when its controller stops, held by its next
// controller, freed at the park deadline or when the task ends.
func follow(tx *store.Tx, before, after *tasks.Task, event, actor string) error {
	moved := after.Running() && (!before.Running() || before.Who() != after.Who())
	if after.Running() && !moved {
		return nil
	}
	step, states := "CONTROLLER_STOPPED", `'held'`
	switch {
	case moved:
		step, states = "NEXT_CONTROLLER", `'parked'`
	case event == "PARK_DEADLINE":
		step, states = "PARK_DEADLINE", `'parked'`
	case after.Final():
		step, states = "TASK_ENDED", liveStates
	}
	found, err := rows(tx, `task = ? AND state IN (`+states+`) ORDER BY since_ms, id`, after.ID)
	if err != nil {
		return err
	}
	for _, r := range found {
		if moved {
			err = move(tx, r, step, after.Who(), map[string]any{"holder": after.Who()})
		} else {
			err = move(tx, r, step, access.Hub, nil)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

func label(found []*row) string {
	text, shown := "", 0
	for _, r := range found {
		rest := len(found) - shown - 1
		candidate := regions.Label(r.File, r.Region)
		if text != "" {
			candidate = text + ", " + candidate
		}
		more := 0
		if rest > 0 {
			more = len(fmt.Sprintf(" +%d more", rest))
		}
		if len(candidate)+more > labelMax {
			break
		}
		text, shown = candidate, shown+1
	}
	if text == "" {
		return fmt.Sprintf("+%d more", len(found))
	}
	if shown < len(found) {
		text += fmt.Sprintf(" +%d more", len(found)-shown)
	}
	return text
}

// freeUnclaimed frees the parked regions of a task that waited for a person, or for an agent to claim it, for
// the park time with nobody working on it, and tells the person whose agent held them.
func freeUnclaimed(db *store.DB) error {
	park := tasks.ParkMS()
	return db.Write(func(tx *store.Tx) error {
		found, err := rows(tx, `state = 'parked' AND task IN (SELECT id FROM tasks WHERE state IN ('blocked', 'ready')
			AND updated_ms <= ?) ORDER BY (SELECT updated_ms FROM tasks WHERE id = task), task, since_ms`, platform.NowMS()-park)
		if err != nil {
			return err
		}
		var order []string
		freed := map[string][]*row{}
		waited := map[string]string{}
		for _, r := range found {
			if err := move(tx, r, "PARK_DEADLINE", access.Hub, nil); err != nil {
				return err
			}
			if freed[r.Task] == nil {
				order = append(order, r.Task)
				t, err := tasks.Get(tx, r.Task)
				if err != nil {
					return err
				}
				waited[r.Task] = t.State
			}
			freed[r.Task] = append(freed[r.Task], r)
		}
		for _, task := range order {
			held := freed[task]
			owner := access.OwnerOf(held[0].Holder)
			if member, err := access.IsMember(tx, owner); err != nil || !member {
				if err != nil {
					return err
				}
				continue
			}
			if _, err := delivery.Notify(tx, delivery.Notice{Thread: task, Space: held[0].Space, To: []string{owner}, Urgency: "normal",
				Text: fmt.Sprintf("Task %s waited %s for the park time with nobody working on it, so the parts of files it "+
					"held are free for other tasks: %s.", task, waiting[waited[task]], label(held))}); err != nil {
				return err
			}
		}
		return nil
	})
}

func init() { tasks.OnMove = append(tasks.OnMove, follow) }

func Register(h *hub.Hub) {
	agents := []string{"agent", "hosted"}
	h.Add("intents",
		hub.Route{Method: "POST", Path: "/v1/intents/request", Roles: agents, Scope: tasks.ByTask(hub.Field("task")), Schema: "intent_request@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					Task, Claim string
					Edits       []edit
				}
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return request(tx, ctx.Caller, b.Task, b.Claim, b.Edits) })
			}},
		hub.Route{Method: "POST", Path: "/v1/intents/check", Roles: agents, Scope: hub.Own, Schema: "intent_check@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					Edits  []edit
					Tasks  []claimed
					Former []string
				}
				ctx.Decode(&b)
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) {
					return check(tx, ctx.Caller, ctx.Repo, b.Edits, b.Tasks, b.Former)
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/intents/release", Roles: agents, Scope: tasks.ByTask(hub.Field("task")), Schema: "intent_release@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					Task, Claim, Commit string
					Intents             []named
				}
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return release(tx, ctx.Caller, b.Task, b.Claim, b.Commit, b.Intents)
				})
			}},
		hub.Route{Method: "GET", Path: "/v1/intents", Roles: []string{"owner", "agent", "hosted", "frontend"}, Scope: hub.Named(hub.Param("repo")),
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return listed(tx, ctx.Repo, ctx.Query["task"]) })
			}},
	)
	h.AddTick(hub.Tick{Name: "intents.free_unclaimed", Run: freeUnclaimed})
}
