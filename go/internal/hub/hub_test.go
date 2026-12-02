package hub_test

import (
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = hubtest.M

var echo = hub.Route{Method: "POST", Path: "/v1/test/{id}/echo", Roles: []string{"owner"}, Scope: hub.Network, Schema: "usage@1",
	Handle: func(ctx *hub.Ctx) (any, error) {
		var v map[string]any
		ctx.Decode(&v)
		return map[string]any{"id": ctx.Query["id"], "who": ctx.Caller.Agent, "body": v}, nil
	}}

func start(t *testing.T) *hubtest.Hub {
	return hubtest.Start(t, nil, network.Register, func(h *hub.Hub) { h.Add("test", echo) })
}

func TestTheFrontDoorChecksTokenRoleSchemaInThatOrder(t *testing.T) {
	h := start(t)
	owner, frontend := h.Owner["jesus"], h.Frontend["jesus"]
	ok, busy := M{"state": "ok", "source": "turn_ok"}, M{"state": "busy", "source": "turn_ok"}
	cases := []struct {
		token  string
		body   M
		status int
		code   string
	}{
		{"", ok, 401, "unauthorized"},
		{"pst_nope", ok, 401, "unauthorized"},
		{frontend, ok, 403, "forbidden"},
		{owner, busy, 400, "invalid_input"},
		{owner, ok, 200, ""},
	}
	for i, c := range cases {
		status, out := h.Post("/v1/test/a%2Fb/echo", c.body, c.token)
		if status != c.status || (c.code != "" && out["error"] != c.code) {
			t.Errorf("case %d: got %d %v", i, status, out)
		}
		if status == 200 && (out["id"] != "a/b" || out["who"] != "jesus") {
			t.Errorf("case %d: %v", i, out)
		}
	}
	if status, out := h.Get("/v1/nothing", owner); status != 404 || out["error"] != "not_found" {
		t.Errorf("unknown route: %d %v", status, out)
	}
}

func TestTheStreamResumesFromLastEventIDAndSeesANewEventBeforeItsNextPing(t *testing.T) {
	h := start(t)
	appendOne := func(n int) string {
		var id string
		h.Write(func(tx *store.Tx) error {
			e, err := events.Append(tx, access.Network, "network.access", "hub", "", M{"n": n})
			id = e.ID
			return err
		})
		return id
	}
	first := appendOne(1)
	appendOne(2)
	s := h.Stream(h.Owner["jesus"], first, "")
	if e := s.NextEvent(t, 2*time.Second); e.Data["n"] != 2.0 {
		t.Fatalf("resumed at %v", e.Data)
	}
	appendOne(3)
	f, ok, _ := s.Next(2 * time.Second)
	if !ok || f.Ping || f.Event == nil || f.Event.Data["n"] != 3.0 {
		t.Fatalf("after a new event the stream sent %+v first", f)
	}
}
