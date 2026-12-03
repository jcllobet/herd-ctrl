package tasks

import (
	"encoding/json"
	"errors"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// ByTask is the repository of the task id names.
func ByTask(id func(ctx *hub.Ctx) string) hub.Scope {
	return hub.ByRow(`SELECT space FROM tasks WHERE id = ?`, id, NoTask)
}

func listSpace(tx *store.Tx, ctx *hub.Ctx) (string, error) {
	if ctx.Query["mine"] != "" {
		return access.Network, nil
	}
	return hub.NormalizeSpace(ctx.Query["repo"]), nil
}

// orLanded runs a write; when it finds the claim gone, a request whose effect already landed answers that instead.
func orLanded(ctx *hub.Ctx, fn, landed func(tx *store.Tx) (map[string]any, error)) (any, error) {
	out, err := hub.Write(ctx, fn)
	var pe *platform.Error
	if !errors.As(err, &pe) || pe.Code != "claim_lost" {
		return out, err
	}
	again, lerr := hub.Read(ctx, landed)
	if lerr != nil || again.(map[string]any) == nil {
		return nil, err
	}
	return again, nil
}

func Register(h *hub.Hub) {
	all := []string{"owner", "agent", "hosted", "frontend"}
	agents := []string{"agent", "hosted"}
	people := []string{"owner", "frontend"}
	h.Hear(hub.People, "suggestion.created", "suggestion.updated")
	byTask := ByTask(hub.Param("id"))
	bySuggestion := hub.ByRow(`SELECT space FROM suggestions WHERE id = ?`, hub.Param("id"), noSuggestion)
	type claimed struct {
		Claim    string          `json:"claim"`
		Question string          `json:"question"`
		Record   json.RawMessage `json:"record"`
		Result   *string         `json:"result"`
		Snapshot *snapshotOf     `json:"snapshot"`
	}
	body := func(ctx *hub.Ctx) claimed {
		var b claimed
		ctx.Decode(&b)
		return b
	}
	h.Add("tasks",
		hub.Route{Method: "POST", Path: "/v1/tasks", Roles: []string{"agent", "hosted", "owner"}, Scope: hub.Named(hub.Field("space")),
			Schema: "task_create@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Title, Text, ID string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return create(tx, ctx.Caller, b.Title, b.Text, ctx.Repo, b.ID)
				})
			}},
		hub.Route{Method: "GET", Path: "/v1/tasks/parked", Roles: people, Scope: hub.Network,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return parked(tx, ctx.Caller) })
			}},
		hub.Route{Method: "GET", Path: "/v1/tasks/{id}", Roles: all, Scope: byTask,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) {
					t, err := readable(tx, ctx.Caller, ctx.Query["id"])
					if err != nil {
						return nil, err
					}
					return shown(tx, t)
				})
			}},
		hub.Route{Method: "GET", Path: "/v1/tasks/{id}/records", Roles: all, Scope: byTask,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) {
					t, err := readable(tx, ctx.Caller, ctx.Query["id"])
					if err != nil {
						return nil, err
					}
					found, err := records(tx, t.ID)
					return map[string]any{"records": found}, err
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/claim", Roles: agents, Scope: byTask, Schema: "task_take@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return claim(tx, ctx.Caller, ctx.Query["id"]) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/renew", Roles: agents, Scope: byTask, Schema: "task_renew@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				b := body(ctx)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return renew(tx, ctx.Caller, ctx.Query["id"], b.Claim) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/snapshot", Roles: agents, Scope: byTask, Schema: "task_snapshot@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				b := body(ctx)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return snapshot(tx, ctx.Caller, ctx.Query["id"], b.Claim, b.Snapshot)
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/records", Roles: agents, Scope: byTask, Schema: "task_records@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				b, id := body(ctx), ctx.Query["id"]
				return orLanded(ctx, func(tx *store.Tx) (map[string]any, error) {
					return postRecordRoute(tx, ctx.Caller, id, b.Claim, b.Record, b.Result)
				}, func(tx *store.Tx) (map[string]any, error) { return recordLanded(tx, ctx.Caller, id, b.Claim, b.Record) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/resume", Roles: agents, Scope: byTask, Schema: "task_take@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return resume(tx, ctx.Caller, ctx.Query["id"]) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/ask", Roles: agents, Scope: byTask, Schema: "task_ask@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				b, id := body(ctx), ctx.Query["id"]
				return orLanded(ctx, func(tx *store.Tx) (map[string]any, error) { return ask(tx, ctx.Caller, id, b.Claim, b.Question) },
					func(tx *store.Tx) (map[string]any, error) { return askLanded(tx, ctx.Caller, id, b.Question) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/answer", Roles: people, Scope: byTask, Schema: "task_answer@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Text string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return answer(tx, ctx.Caller, ctx.Query["id"], b.Text) })
			}},
		hub.Route{Method: "POST", Path: "/v1/tasks/{id}/cancel", Roles: all, Scope: byTask, Schema: "task_cancel@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Reason, By string }
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(b.By); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return cancel(tx, ctx.Caller, ctx.Query["id"], b.Reason) })
			}},
		hub.Route{Method: "POST", Path: "/v1/suggestions", Roles: all, Scope: hub.Network, Schema: "suggestion_submit@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b submission
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return submitSuggestion(tx, ctx.Caller, b) })
			}},
		hub.Route{Method: "GET", Path: "/v1/suggestions", Roles: all, Scope: hub.ByFunc(listSpace, nil),
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return listing(tx, ctx.Caller, ctx.Query) })
			}},
		hub.Route{Method: "POST", Path: "/v1/suggestions/{id}/accept", Roles: people, Scope: bySuggestion,
			Schema: "suggestion_accept@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Note, By string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return accept(tx, ctx.Caller, ctx.Query["id"], b.Note, b.By)
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/suggestions/{id}/decline", Roles: people, Scope: bySuggestion,
			Schema: "suggestion_decline@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Reason, By string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					return decline(tx, ctx.Caller, ctx.Query["id"], b.Reason, b.By)
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/suggestions/{id}/withdraw", Roles: all, Scope: hub.Network, Schema: "task_take@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return withdraw(tx, ctx.Caller, ctx.Query["id"]) })
			}},
	)
	h.AddTick(hub.Tick{Name: "tasks.watch", Run: watch})
}
