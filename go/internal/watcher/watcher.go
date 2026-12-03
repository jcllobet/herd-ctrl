// Package watcher is the hub component for the handoff watcher. Each tick it wakes agents whose usage reset
// to resume their paused tasks, and offers every other paused task to the best agent that may take it: one of
// its owner's own agents first, or, with token sharing on, a teammate's takeover session within that
// teammate's caps, reserve and quiet hours, after the owner's veto window. Every rule is checked again when
// the agent claims.
package watcher

import (
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

const usagePauses = `state IN ('paused', 'offered') AND paused_reason IN ('usage_limit', 'rate_limit', 'usage_low') AND resets_at_ms <= ?`

// resumeWakes wakes each agent paused for usage once its usage resets, to resume its own task.
func resumeWakes(tx *store.Tx, now int64) error {
	due, err := tasks.Due(tx, usagePauses, now)
	if err != nil {
		return err
	}
	for _, t := range due {
		if _, err := delivery.QueueWake(tx, delivery.WakeRequest{Agent: platform.Deref(t.PausedBy), Space: t.Space, Thread: t.ID,
			Reason: delivery.WakeResume, Task: t.ID, DueMS: t.ResetsAtMS, DeadlineMS: platform.Deref(t.ParkDeadlineMS)}); err != nil {
			return err
		}
	}
	return nil
}

// watch is the watcher's tick: resume wakes, then each paused or offered task in its own transaction, so one
// that fails leaves the others moving.
func watch(db *store.DB) error {
	now := platform.NowMS()
	if err := db.Write(func(tx *store.Tx) error { return resumeWakes(tx, now) }); err != nil {
		return err
	}
	return tasks.EachDue(db, "watcher.handoff_failed", `state IN ('paused', 'offered')`,
		func(tx *store.Tx, t *tasks.Task) error { return step(tx, t, now) })
}

func init() {
	tasks.OnMove = append(tasks.OnMove, follow)
	tasks.HandBack = append(tasks.HandBack, overReserve)
	tasks.OnShow = append(tasks.OnShow, showOffer)
}

func Register(h *hub.Hub) {
	people := []string{"owner", "frontend"}
	type decided struct{ Reason, By string }
	byHandoff := hub.ByRow(`SELECT space FROM handoffs WHERE id = ?`, hub.Param("id"), noHandoff)
	h.Add("watcher",
		hub.Route{Method: "GET", Path: "/v1/network/me/takeovers", Roles: people, Scope: hub.Network,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) {
					list, err := takeoversOf(tx, ctx.Caller.Owner, platform.NowMS())
					return map[string]any{"takeovers": list}, err
				})
			}},
		hub.Route{Method: "GET", Path: "/v1/handoffs/next", Roles: []string{"agent"}, Scope: hub.Own,
			Handle: func(ctx *hub.Ctx) (any, error) {
				if err := ctx.Caller.ReadsOwn(ctx.Query["agent"], "handoffs"); err != nil {
					return nil, err
				}
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return nextFor(tx, ctx.Caller.Agent) })
			}},
		hub.Route{Method: "POST", Path: "/v1/handoffs/{id}/claim", Roles: []string{"agent"}, Scope: hub.Own,
			Schema: "handoff_claim@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var held map[string]any
				var refused error
				err := ctx.DB.Write(func(tx *store.Tx) (err error) {
					held, refused, err = claim(tx, ctx.Caller, ctx.Query["id"])
					return
				})
				if err != nil {
					return nil, err
				}
				if refused != nil {
					return nil, refused
				}
				return held, nil
			}},
		hub.Route{Method: "POST", Path: "/v1/handoffs/{id}/veto", Roles: people, Scope: byHandoff,
			Schema: "handoff_veto@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b decided
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(b.By); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return veto(tx, ctx.Caller, ctx.Query["id"], b.Reason) })
			}},
		hub.Route{Method: "POST", Path: "/v1/handoffs/{id}/approve", Roles: people, Scope: byHandoff,
			Schema: "handoff_approve@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b decided
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(b.By); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return approve(tx, ctx.Caller, ctx.Query["id"]) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/hand-back", Roles: people, Scope: tasks.ByTask(hub.Param("id")),
			Schema: "hand_back@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b decided
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(b.By); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return handBack(tx, ctx.Caller, ctx.Query["id"], b.Reason) })
			}},
	)
	h.AddTick(hub.Tick{Name: "watcher.watch", Run: watch})
}
