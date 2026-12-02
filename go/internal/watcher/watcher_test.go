package watcher

import (
	"encoding/json"
	"fmt"
	"net/url"
	"reflect"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
)

// Ports of test_flow_handoff (the hub's side), and the watcher's parts of test_flow_resume and test_flow_pause.

type M = hubtest.M

const (
	space  = "github.com/acme/payments"
	jesus  = "jesus/claude"
	jan    = "jan/claude"
	taker  = "jan/claude-code#tk1"
	taker2 = "jan/claude-code#tk2"
	start  = 1_800_000_000_000
	hours3 = 3 * 60 * 60 * 1000
)

// The handoff chart, and the task chart's moves of an offered task, which only the watcher makes.
func TestMain(m *testing.M) { hubtest.CoverCharts(m, "handoff", "task:offered", "task:paused:OFFER") }

func baseTaker() Taker {
	util := 0.3
	terms := network.Terms{Take: "on", Give: "window", WindowS: 120, Repos: []string{space}, AtOnce: 1, Daily: 3,
		Reserve: 0.5, Sessions: "on"}
	return Taker{Agent: taker, Owner: "jan", Harness: "claude-code", Takeover: true, Presence: "idle", PresenceMS: 1,
		Usage: "ok", Utilization: &util, Member: true, Reads: true, Terms: terms}
}

func TestEachRuleRefusesAnAgentOnItsOwnAndThePausedOwnersAgentsComeFirst(t *testing.T) {
	pause := Pause{Task: "t_1", Space: space, Origin: "jesus", PausedBy: jesus, Reason: "usage_low", Epoch: 1,
		SharingOn: true, Give: "window", Now: start}
	with := func(f func(*Taker)) Taker { x := baseTaker(); f(&x); return x }
	paused := func(f func(*Pause)) Pause { p := pause; f(&p); return p }
	half, nine := 0.5, 0.9
	rows := []struct {
		t    Taker
		p    Pause
		want string
	}{
		{baseTaker(), pause, ""},
		{with(func(x *Taker) { x.Member = false }), pause, "not_a_member"},
		{with(func(x *Taker) { x.Reads = false }), pause, "cannot_read"},
		{with(func(x *Taker) { x.Presence = "offline" }), pause, "offline"},
		{with(func(x *Taker) { x.Harness = "" }), pause, "no_intent_hook"},
		{with(func(x *Taker) { x.Offered = true }), pause, "offered_in_this_pause"},
		{with(func(x *Taker) { x.HandedBack = true }), pause, "handed_back_in_this_pause"},
		{with(func(x *Taker) { x.Usage = "low" }), pause, "usage_not_ok"},
		{with(func(x *Taker) { x.Terms.Sessions = "off" }), pause, "takeover_sessions_off"},
		{with(func(x *Taker) { x.Owner, x.Takeover, x.Presence = "jesus", false, "busy_interruptible" }), pause, "session_busy"},
		{baseTaker(), paused(func(p *Pause) { p.SharingOn = false }), "token_sharing_off"},
		{baseTaker(), paused(func(p *Pause) { p.Give = "never" }), "owner_never_gives"},
		{with(func(x *Taker) { x.Terms.Take = "off" }), pause, "allow_off"},
		{with(func(x *Taker) { x.Terms.Repos = []string{"github.com/acme/other"} }), pause, "repository_not_listed"},
		{with(func(x *Taker) { x.Terms.Quiet = &network.QuietHours{From: "00:00", To: "23:59", TZ: "UTC"} }), pause, "quiet_hours"},
		{with(func(x *Taker) { x.Running = 1 }), pause, "at_once_cap"},
		{with(func(x *Taker) { x.Today = 3 }), pause, "daily_cap"},
		{with(func(x *Taker) { x.Utilization = &half }), pause, "reserve_line"},
		{with(func(x *Taker) { x.Takeover = false }), pause, "not_a_takeover_session"},
		{with(func(x *Taker) { x.Holding = 1 }), pause, "takeover_busy"},
		{with(func(x *Taker) {
			x.Owner, x.Takeover = "jesus", false
			x.Terms = network.Terms{Take: "off", Give: "window", Repos: []string{"*"}, AtOnce: 1, Daily: 3, Reserve: 0.5, Sessions: "off"}
		}), paused(func(p *Pause) { p.SharingOn = false }), ""},
	}
	for _, r := range rows {
		if got := Refusal(r.t, r.p, false); got != r.want {
			t.Errorf("%+v: got %q, want %q", r.t, got, r.want)
		}
	}
	busy := with(func(x *Taker) { x.Owner, x.Takeover, x.Presence = "jesus", false, "busy_interruptible" })
	hubtest.Eq(t, []string{Refusal(busy, pause, false), Refusal(busy, pause, true)}, []string{"session_busy", ""})
	mine := with(func(x *Taker) { x.Agent, x.Owner, x.Utilization, x.PresenceMS = "jesus/codex#1", "jesus", &nine, 50 })
	idleLonger := with(func(x *Taker) { x.Agent, x.PresenceMS = taker2, 1 })
	later := with(func(x *Taker) { x.PresenceMS = 9 })
	ranked := []Taker{later, idleLonger, mine}
	for i := range ranked {
		for j := i + 1; j < len(ranked); j++ {
			if before(ranked[j], ranked[i], pause) {
				ranked[i], ranked[j] = ranked[j], ranked[i]
			}
		}
	}
	hubtest.Eq(t, []string{ranked[0].Agent, ranked[1].Agent, ranked[2].Agent}, []string{"jesus/codex#1", taker2, taker})
}

type handoffCase struct{ *hubtest.Case }

func newHandoffCase(t *testing.T) *handoffCase {
	t.Setenv("PASTOR_HANDOFF_OFFER_S", "60")
	c := &handoffCase{hubtest.NewCase(t, start, nil, registry.Register, network.Register, delivery.Register, tasks.Register, Register)}
	c.Join(jesus, space, "", true)
	c.Join(jan, space, "", true)
	c.takeoverAgent(taker)
	return c
}

func (c *handoffCase) takeoverAgent(agent string) {
	c.T.Helper()
	c.JoinCard(M{"agent": agent, "space": space, "kind": "local_harness", "harness": "claude-code", "takeover": true}, true)
}

func (c *handoffCase) put(path string, body M, owner string) M {
	c.T.Helper()
	status, out := c.Put(path, body, c.Owner[owner])
	if status != 200 {
		c.T.Fatalf("%s: %d %v", path, status, out)
	}
	return out
}

func merged(base M, more M) M {
	out := M{}
	for k, v := range base {
		out[k] = v
	}
	for k, v := range more {
		out[k] = v
	}
	return out
}

func (c *handoffCase) share(jesusTerms, janTerms M) {
	c.put("/v1/network/settings", M{"token_sharing": "on"}, "jesus")
	c.put("/v1/network/me/handoffs", merged(M{"give": "auto"}, jesusTerms), "jesus")
	c.put("/v1/network/me/handoffs", merged(M{"take": "on", "sessions": "on"}, janTerms), "jan")
}

type held struct{ task, claim string }

func (c *handoffCase) claimed() held {
	c.T.Helper()
	task := c.As(jesus).OK("/v1/tasks", M{"text": "Add the refunds CSV export"})["id"].(string)
	return held{task, c.As(jesus).OK("/v1/tasks/"+task+"/claim", M{})["claim"].(string)}
}

func (c *handoffCase) record(task string, seq int, agent, kind, reason string, extra M) M {
	r := hubtest.Record(task, space, seq, agent, kind, extra)
	if reason != "" {
		r["reason"] = reason
	}
	return r
}

func (c *handoffCase) paused(reason string, resetsInMS int64) held {
	c.T.Helper()
	h := c.claimed()
	rec := c.record(h.task, 1, jesus, "paused", reason, M{"resets_at_ms": platform.NowMS() + resetsInMS})
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": rec})
	return h
}

func (c *handoffCase) task(id string) M {
	c.T.Helper()
	return c.OK("/v1/tasks/"+id, nil, c.Owner["jesus"])
}

func (c *handoffCase) offerOf(task string) M {
	shown, _ := c.task(task)["handoff"].(M)
	return shown
}

func (c *handoffCase) next(agent string) M {
	c.T.Helper()
	status, out := c.Get("/v1/handoffs/next", c.Tokens[agent])
	if status != 200 {
		c.T.Fatalf("next: %d %v", status, out)
	}
	return out
}

func (c *handoffCase) notices(owner, kind string) []string {
	c.T.Helper()
	var out []string
	c.Write(func(tx *store.Tx) error {
		rows, err := tx.Query(`SELECT m.body FROM messages m JOIN receipts r ON r.message = m.id WHERE r.recipient = ?
			AND m.body LIKE ? ORDER BY m.sent_ms, m.rowid`, owner, `%"handoff_`+kind+`"%`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var body string
			rows.Scan(&body)
			out = append(out, body)
		}
		return rows.Err()
	})
	return out
}

func (c *handoffCase) usage(agent string, body M) {
	c.T.Helper()
	c.As(agent).OK("/v1/agents/"+url.PathEscape(agent)+"/usage", body)
}

func (c *handoffCase) refused(status int, code, path string, body any, token string) {
	c.T.Helper()
	got, out := c.Post(path, body, token)
	if got != status || out["error"] != code {
		c.T.Fatalf("%s: got %d %v, want %d %s", path, got, out, status, code)
	}
}

func TestAPausedTaskWalksTheHandoffChartAsHandoffTLADoes(t *testing.T) {
	c := newHandoffCase(t)
	c.share(M{"give": "window", "window_s": 3600}, nil)
	c.takeoverAgent(taker2)
	h := c.paused("usage_low", hours3)
	c.Tick(0)
	shown := c.task(h.task)
	hubtest.Eq(t, []any{shown["state"], shown["handoff"].(M)["agent"]}, []any{"offered", taker})
	first := shown["handoff"].(M)["id"].(string)
	c.refused(409, "invalid_state", "/v1/handoffs/"+first+"/claim", M{}, c.Tokens[taker])
	c.refused(403, "forbidden", "/v1/handoffs/"+first+"/veto", M{}, c.Owner["jan"])
	c.OK("/v1/handoffs/"+first+"/veto", M{"reason": "mine"}, c.Owner["jesus"])
	c.Tick(0)
	hubtest.Eq(t, []any{c.task(h.task)["state"], c.task(h.task)["handoff"]}, []any{"paused", nil})

	resumed := c.As(jesus).OK("/v1/tasks/"+h.task+"/resume", M{})
	c.put("/v1/network/me/handoffs", M{"give": "auto"}, "jesus")
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", M{"claim": resumed["claim"], "record": c.record(h.task, 2, jesus, "paused", "stopped", nil)})
	c.Tick(0)
	second := c.offerOf(h.task)["id"].(string)
	taken := c.As(taker).OK("/v1/handoffs/"+second+"/claim", M{})
	hubtest.Eq(t, []any{taken["task"].(M)["state"], taken["task"].(M)["controller"], taken["handoff"], taken["record_seq"]},
		[]any{"working", taker, second, 2.0})
	c.refused(409, "claim_lost", "/v1/tasks/"+h.task+"/renew", M{"claim": resumed["claim"]}, c.Tokens[jesus])
	c.As(taker).OK("/v1/tasks/"+h.task+"/renew", M{"claim": taken["claim"]})
	hubtest.Eq(t, len(c.notices("jesus", "moved")), 1)
	hubtest.Eq(t, c.Scalar(`SELECT hops FROM tasks WHERE id = ?`, h.task), int64(1))
	var running []any
	for _, e := range c.Events("takeover.started") {
		running = append(running, []any{e.Data["agent"], e.Data["taker"], e.Data["from"], e.Data["today"], e.Data["daily"], e.Data["usage"]})
	}
	hubtest.Eq(t, running, []any{[]any{taker, "jan", "jesus", 1.0, 3.0, "ok"}})
}

func (c *handoffCase) expire(offer string) {
	c.Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`UPDATE handoffs SET deadline_ms = ? WHERE id = ?`, platform.NowMS()-1, offer)
		return err
	})
}

func TestAClaimWinsOnceOnlyWhileItsOfferIsOpenAndItsTakerStillFits(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, M{"at_once": 5})
	ends := []struct {
		name string
		act  func(task, offer string)
	}{
		{"vetoed", func(task, offer string) { c.OK("/v1/handoffs/"+offer+"/veto", M{}, c.Owner["jesus"]) }},
		{"resumed", func(task, offer string) { c.As(jesus).OK("/v1/tasks/"+task+"/resume", M{}) }},
		{"expired", func(task, offer string) { c.expire(offer) }},
		{"allow_off", func(task, offer string) { c.put("/v1/network/me/handoffs", M{"take": "off"}, "jan") }},
		{"taker_low", func(task, offer string) {
			c.usage(taker, M{"state": "low", "utilization": 0.95, "window": "five_hour", "resets_at_ms": platform.NowMS() + hours3,
				"source": "status_line"})
		}},
		{"claimed", func(task, offer string) { c.As(taker).OK("/v1/handoffs/"+offer+"/claim", M{}) }},
	}
	got := M{}
	var offer string
	for _, end := range ends {
		c.put("/v1/network/me/handoffs", M{"take": "on"}, "jan")
		c.usage(taker, M{"state": "ok", "utilization": 0.1, "source": "status_line"})
		task := c.paused("stopped", hours3).task
		c.Tick(0)
		offer = c.offerOf(task)["id"].(string)
		end.act(task, offer)
		status, refused := c.As(taker).Post("/v1/handoffs/"+offer+"/claim", M{})
		shown := c.task(task)
		got[end.name] = []any{status, refused["error"], shown["state"], shown["controller"]}
	}
	hubtest.Eq(t, got, M{"claimed": []any{409, "claim_lost", "working", taker},
		"vetoed":    []any{409, "claim_lost", "paused", nil},
		"resumed":   []any{409, "claim_lost", "working", jesus},
		"expired":   []any{409, "claim_lost", "paused", nil},
		"allow_off": []any{403, "forbidden", "paused", nil},
		"taker_low": []any{403, "forbidden", "paused", nil}})
	c.refused(404, "not_found", "/v1/handoffs/"+offer+"/claim", M{}, c.Tokens[jan])
	var ended []any
	for _, e := range c.Events("handoff.claimed", "handoff.vetoed", "handoff.closed", "handoff.expired") {
		ended = append(ended, []any{e.Type, e.Data["ended"]})
	}
	hubtest.Eq(t, ended, []any{[]any{"handoff.vetoed", "vetoed"}, []any{"handoff.closed", "resume"},
		[]any{"handoff.expired", "deadline"}, []any{"handoff.closed", "allow_off"}, []any{"handoff.closed", "usage_not_ok"},
		[]any{"handoff.claimed", "claim"}})
}

func TestWithNobodyToTakeItTheOwnerIsToldOnceAndNothingOfOthers(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, M{"repos": []string{"github.com/acme/secret"}})
	h := c.paused("usage_low", hours3)
	for i := 0; i < 3; i++ {
		c.Tick(0)
	}
	told := c.notices("jesus", "nobody")
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], "no teammate's agent can take it now") {
		t.Fatal(told[0])
	}
	for _, private := range []string{"acme/secret", "jan", "allow", "quiet", "reserve", "cap"} {
		if strings.Contains(told[0], private) {
			t.Errorf("the notice tells %q: %s", private, told[0])
		}
	}
	hubtest.Eq(t, c.task(h.task)["state"], "paused")
}

func TestAUsagePauseThatResetsSoonWaitsForItsOwnAgent(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, nil)
	h := c.paused("usage_limit", 60*1000)
	c.Tick(0)
	hubtest.Eq(t, []any{c.task(h.task)["state"], len(c.notices("jesus", "nobody"))}, []any{"paused", 0})
	c.Clock.Advance(60*1000 + 15*60*1000)
	c.As(taker).OK("/v1/agents/signal", M{"signal": "heartbeat"})
	c.Tick(0)
	hubtest.Eq(t, []any{c.task(h.task)["state"], c.offerOf(h.task)["agent"]}, []any{"offered", taker})
}

func TestTheWatcherCarriesOnAHandoffFromTheStoredRowsAfterARestart(t *testing.T) {
	c := newHandoffCase(t)
	c.share(M{"give": "window", "window_s": 1}, nil)
	h := c.paused("usage_low", hours3)
	c.Tick(0)
	offer := c.offerOf(h.task)["id"]
	hubtest.Eq(t, c.next(taker), M(nil))
	restarted, err := store.Open(c.DB.Path)
	if err != nil {
		t.Fatal(err)
	}
	defer restarted.Close()
	c.Clock.Advance(1100)
	if err := watch(restarted); err != nil {
		t.Fatal(err)
	}
	hubtest.Eq(t, c.next(taker)["handoff"], offer)
	c.As(taker).OK(fmt.Sprintf("/v1/handoffs/%s/claim", offer), M{})
}

func TestTheOwnersVetoSettingDecidesWhenTheTakerIsWoken(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, nil)
	woken := M{}
	for _, give := range []string{"auto", "window", "ask", "never"} {
		c.put("/v1/network/me/handoffs", M{"give": give, "window_s": 1}, "jesus")
		task := c.paused("stopped", hours3).task
		c.Tick(0)
		offer := c.offerOf(task)
		seen := []M{c.next(taker)}
		c.Tick(1100)
		seen = append(seen, c.next(taker))
		if give == "ask" {
			c.OK("/v1/handoffs/"+offer["id"].(string)+"/approve", M{}, c.Owner["jesus"])
			seen = append(seen, c.next(taker))
		}
		var marks []bool
		for _, n := range seen {
			marks = append(marks, n != nil && offer != nil && n["handoff"] == offer["id"])
		}
		woken[give] = marks
		if offer != nil {
			c.OK("/v1/handoffs/"+offer["id"].(string)+"/veto", M{}, c.Owner["jesus"])
		}
	}
	hubtest.Eq(t, woken, M{"auto": []bool{true, true}, "window": []bool{false, true}, "ask": []bool{false, false, true},
		"never": []bool{false, false}})
	if told := c.notices("jesus", "nobody"); !strings.Contains(told[0], "never to go to teammates") {
		t.Fatal(told)
	}
}

func TestATakeoverHandedBackByItsTakerOrPastTheReserveLineIsNotOfferedBack(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, M{"at_once": 5})
	c.takeoverAgent(taker2)
	type taken struct{ task, agent, claim string }
	var held []taken
	for i := 0; i < 2; i++ {
		h := c.paused("stopped", hours3)
		c.Tick(0)
		offer := c.offerOf(h.task)
		agent := offer["agent"].(string)
		held = append(held, taken{h.task, agent, c.As(agent).OK("/v1/handoffs/"+offer["id"].(string)+"/claim", M{})["claim"].(string)})
	}
	stopped, reserve := held[0], held[1]
	hubtest.Eq(t, []string{stopped.agent, reserve.agent}, []string{taker, taker2})
	c.refused(403, "forbidden", "/v1/tasks/"+stopped.task+"/hand-back", M{}, c.Owner["jesus"])
	c.OK("/v1/tasks/"+stopped.task+"/hand-back", M{"reason": "my machine"}, c.Owner["jan"])
	c.Tick(0)
	c.usage(reserve.agent, M{"state": "ok", "utilization": 0.6, "window": "five_hour", "source": "status_line"})
	c.As(reserve.agent).OK("/v1/tasks/"+reserve.task+"/records", M{"claim": reserve.claim, "record": c.record(reserve.task, 2, reserve.agent, "checkin", "", nil)})
	c.usage(reserve.agent, M{"state": "ok", "utilization": 0.1, "source": "status_line"})
	c.Tick(0)
	for _, row := range []struct {
		task string
		last []any
	}{{stopped.task, []any{"paused", "handed_back"}}, {reserve.task, []any{"checkin", nil}}} {
		shown := c.task(row.task)
		hubtest.Eq(t, []any{shown["state"], shown["paused"].(M)["reason"], shown["handoff"]}, []any{"paused", "handed_back", nil})
		kept := c.As(jesus).OK("/v1/tasks/"+row.task+"/records", nil)["records"].([]any)
		first, last := kept[0].(M), kept[len(kept)-1].(M)
		hubtest.Eq(t, []any{first["agent"], []any{last["kind"], last["reason"]}}, []any{jesus, row.last})
	}
	var ended []any
	for _, e := range c.Events("takeover.ended") {
		ended = append(ended, []any{e.Data["agent"], e.Data["ended"]})
	}
	hubtest.Eq(t, ended, []any{[]any{taker, "handed_back"}, []any{taker2, "handed_back"}})
	listed := c.OK("/v1/network/me/takeovers", nil, c.Owner["jan"])["takeovers"].([]any)
	var states []any
	for _, l := range listed {
		states = append(states, []any{l.(M)["task"], l.(M)["from"], l.(M)["state"]})
	}
	hubtest.Eq(t, states, []any{[]any{stopped.task, "jesus", "handed_back"}, []any{reserve.task, "jesus", "handed_back"}})
	hubtest.Eq(t, c.OK("/v1/network/me/takeovers", nil, c.Owner["jesus"])["takeovers"], []any{})
}

func TestATaskStopsMovingAfterThreeMovesAndItsOwnerIsToldOnce(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, M{"at_once": 5})
	c.takeoverAgent(taker2)
	task := c.paused("stopped", hours3).task
	var takers []string
	for seq := 2; seq <= 4; seq++ {
		c.Tick(0)
		offer := c.offerOf(task)
		agent := offer["agent"].(string)
		claim := c.As(agent).OK("/v1/handoffs/"+offer["id"].(string)+"/claim", M{})["claim"]
		takers = append(takers, agent)
		c.As(agent).OK("/v1/tasks/"+task+"/records", M{"claim": claim, "record": c.record(task, seq, agent, "paused", "stopped", nil)})
	}
	c.Tick(0)
	c.Tick(0)
	hubtest.Eq(t, takers, []string{taker, taker2, taker})
	hubtest.Eq(t, []any{c.task(task)["state"], c.task(task)["handoff"]}, []any{"paused", nil})
	told := c.notices("jesus", "hops")
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], "has moved 3 times") {
		t.Fatal(told[0])
	}
}

func TestAHandoffWakeIsClaimedOnceAndEndsWithItsOffer(t *testing.T) {
	c := newHandoffCase(t)
	c.share(nil, nil)
	task := c.paused("stopped", hours3).task
	c.Tick(0)
	offer := c.offerOf(task)["id"].(string)
	var queued []any
	for _, e := range c.Events("wake.queued") {
		if e.Data["reason"] != "message" {
			queued = append(queued, []any{e.Data["agent"], e.Data["reason"], e.Data["handoff"], e.Data["task"]})
		}
	}
	hubtest.Eq(t, queued, []any{[]any{taker, "handoff", offer, task}})
	w := c.As(taker).OK("/v1/wakes/next", nil)
	for i := 0; i < 2; i++ {
		c.As(taker).OK("/v1/wakes/"+w["wake"].(string)+"/ack", M{})
	}
	hubtest.Eq(t, c.As(taker).OK("/v1/wakes/"+w["wake"].(string)+"/claim", M{})["state"], "claimed")
	c.refused(409, "claim_lost", "/v1/wakes/"+w["wake"].(string)+"/claim", M{}, c.Tokens[taker])
	claim := c.As(taker).OK("/v1/handoffs/"+offer+"/claim", M{})["claim"]
	c.refused(409, "claim_lost", "/v1/handoffs/"+offer+"/claim", M{}, c.Tokens[taker])
	var claimed []string
	for _, e := range c.Events("handoff.claimed") {
		claimed = append(claimed, e.Actor)
	}
	hubtest.Eq(t, claimed, []string{taker})

	// A wake the daemon never took is claimed with its offer, or expires when the offer ends another way.
	ends := map[string]string{}
	for _, end := range []string{"claim", "veto"} {
		if claim != nil {
			c.As(taker).OK("/v1/tasks/"+task+"/records", M{"claim": claim, "record": c.record(task, 2, taker, "completed", "", nil)})
			claim = nil
		}
		task = c.paused("stopped", hours3).task
		c.Tick(0)
		o := c.offerOf(task)["id"].(string)
		if end == "claim" {
			claim = c.As(taker).OK("/v1/handoffs/"+o+"/claim", M{})["claim"]
		} else {
			c.OK("/v1/handoffs/"+o+"/veto", M{}, c.Owner["jesus"])
		}
		ends[end] = c.Scalar(`SELECT state FROM wakes WHERE handoff = ?`, o).(string)
	}
	hubtest.Eq(t, ends, map[string]string{"claim": "claimed", "veto": "expired"})
}

// An offer to the owner's own session is claimed even once that session is busy: taking the wake is what
// made it busy, and the card says the task is offered to it, not that it already went there.
func TestTheOwnersOwnSessionClaimsItsOfferOnceItIsBusy(t *testing.T) {
	c := newHandoffCase(t)
	const mine = "jesus/claude-code#s2"
	c.JoinCard(M{"agent": mine, "space": space, "kind": "local_harness", "harness": "claude-code"}, true)
	h := c.paused("session_closed", 0)
	c.Tick(0)
	offer := c.offerOf(h.task)
	hubtest.Eq(t, []any{c.task(h.task)["state"], offer["agent"]}, []any{"offered", mine})
	hubtest.Eq(t, c.Events("handoff.offered")[0].Data["text"],
		fmt.Sprintf("%s paused (session_closed). Task %s is offered to %s now.", jesus, h.task, mine))
	c.Signal(mine, "wake")
	taken := c.As(mine).OK("/v1/handoffs/"+offer["id"].(string)+"/claim", M{})
	hubtest.Eq(t, taken["task"].(M)["controller"], mine)
}

// The owner's own agents are what the owner can act on; the network's token sharing is about a teammate's
// usage and says nothing about a task that stays with its own person.
func TestTheNobodyNoticeNamesTheOwnersOwnAgentsAndNotTokenSharing(t *testing.T) {
	c := newHandoffCase(t)
	const mine = "jesus/claude-code#s2"
	c.JoinCard(M{"agent": mine, "space": space, "kind": "local_harness", "harness": "claude-code"}, true)
	c.Signal(mine, "prompt")
	h := c.paused("stopped", hours3)
	c.Tick(0)
	told := c.notices("jesus", "nobody")
	hubtest.Eq(t, len(told), 1)
	if !strings.Contains(told[0], "session busy") || strings.Contains(told[0], "token sharing") {
		t.Fatal(told[0])
	}
	hubtest.Eq(t, c.task(h.task)["state"], "paused")
}

func TestTheOfferCardSaysWhoPausedWhyAtWhatUsageAndWhenTheTakerIsWoken(t *testing.T) {
	c := newHandoffCase(t)
	c.share(M{"give": "window", "window_s": 300}, nil)
	resets := int64(start + hours3)
	c.usage(jesus, M{"state": "low", "utilization": 0.92, "window": "five_hour", "resets_at_ms": resets, "source": "status_line"})
	h := c.paused("usage_low", hours3)
	c.Tick(0)
	offered := c.Events("handoff.offered")
	hubtest.Eq(t, len(offered), 1)
	card := offered[0].Data
	text := fmt.Sprintf("%s paused (usage_low at 92%% of its 5-hour window, resets %s). Task %s is offered to %s in 5 minutes. Veto to keep it.",
		jesus, when(&resets), h.task, taker)
	hubtest.Eq(t, []any{card["text"], card["reason"], card["hops"], card["usage"], card["give"], card["from"]},
		[]any{text, "usage_low", 0.0, strings.TrimSpace(text[len(jesus+" paused (usage_low"):strings.Index(text, ")")]), "window", jesus})
	raw, _ := json.Marshal(card)
	decoded, _ := contract.Decode(raw)
	if err := contract.Check("handoff@1", decoded); err != nil {
		t.Fatal(err)
	}
	var said []string
	for _, e := range c.Events("message.sent") {
		if e.Data["from"] == "hub" && e.Thread == h.task {
			for _, d := range e.Data["data"].([]any) {
				if d.(M)["schema"] == cardSchema {
					said = append(said, e.Data["text"].(string))
				}
			}
		}
	}
	hubtest.Eq(t, said, []string{text})
}

func TestAnAgentPausedForUsageIsWokenWhenItResetsAndHoldsItsTaskAgain(t *testing.T) {
	c := newHandoffCase(t)
	h := c.paused("usage_limit", 2000)
	c.Tick(0)
	hubtest.Eq(t, []any{c.task(h.task)["state"], c.next(jesus)}, []any{"paused", M(nil)})
	hubtest.Eq(t, c.resumeWakes(), 0)
	c.Tick(2100)
	c.Tick(0)
	hubtest.Eq(t, c.resumeWakes(), 1)
	var w M
	for w = c.As(jesus).OK("/v1/wakes/next", nil); w["reason"] == "message"; w = c.As(jesus).OK("/v1/wakes/next", nil) {
		c.As(jesus).OK("/v1/wakes/"+w["wake"].(string)+"/claim", M{})
	}
	hubtest.Eq(t, []any{w["reason"], w["task"]}, []any{"resume", h.task})
	c.As(jesus).OK("/v1/wakes/"+w["wake"].(string)+"/claim", M{})
	back := c.As(jesus).OK("/v1/tasks/"+h.task+"/resume", M{})
	hubtest.Eq(t, []any{back["task"].(M)["state"], back["task"].(M)["controller"]}, []any{"working", jesus})
}

func (c *handoffCase) resumeWakes() int {
	n := 0
	for _, e := range c.Events("wake.queued") {
		if e.Data["reason"] == "resume" {
			n++
		}
	}
	return n
}

func TestOnlyTheOfferedAgentClaimsAndOnlyThePausedTasksOwnerDecides(t *testing.T) {
	c := newHandoffCase(t)
	c.share(M{"give": "ask"}, nil)
	task := c.paused("stopped", hours3).task
	c.Tick(0)
	offer := c.offerOf(task)["id"].(string)
	c.refused(404, "not_found", "/v1/handoffs/"+offer+"/claim", M{}, c.Tokens[jan])
	c.refused(409, "invalid_state", "/v1/handoffs/"+offer+"/claim", M{}, c.Tokens[taker])
	c.refused(403, "forbidden", "/v1/handoffs/"+offer+"/approve", M{"by": "jan"}, c.Owner["jesus"])
	c.refused(403, "forbidden", "/v1/handoffs/"+offer+"/approve", M{}, c.Owner["jan"])
	c.refused(404, "not_found", "/v1/handoffs/h_NONE/veto", M{}, c.Owner["jesus"])
	status, out := c.Get("/v1/handoffs/next?agent="+url.QueryEscape(taker2), c.Tokens[taker])
	hubtest.Eq(t, []any{status, out["error"]}, []any{403, "forbidden"})
	approved := c.OK("/v1/handoffs/"+offer+"/approve", M{"by": "jesus"}, c.Frontend["jesus"])
	hubtest.Eq(t, []any{approved["state"], approved["opens_ms"]}, []any{"open", float64(start)})
	again := c.OK("/v1/handoffs/"+offer+"/approve", M{}, c.Owner["jesus"])
	hubtest.Eq(t, again["deadline_ms"], approved["deadline_ms"])
	c.As(taker).OK("/v1/handoffs/"+offer+"/claim", M{})
	c.refused(409, "invalid_state", "/v1/handoffs/"+offer+"/veto", M{}, c.Owner["jesus"])
	if !reflect.DeepEqual(c.next(taker), M(nil)) {
		t.Fatal("a claimed offer is still next")
	}
}
