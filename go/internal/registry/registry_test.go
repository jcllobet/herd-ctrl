package registry_test

import (
	"fmt"
	"net/url"
	"reflect"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = hubtest.M

const (
	start = 1_800_000_000_000
	space = "github.com/jcllobet/pastor-ai"
)

func TestMain(m *testing.M) { hubtest.CoverCharts(m, "presence", "usage") }

func startHub(t *testing.T) *hubtest.Hub { return hubtest.Start(t, nil, registry.Register) }

func caller(h *hubtest.Hub, token string) *access.Caller {
	var c *access.Caller
	h.DB.Read(func(tx *store.Tx) (err error) { c, err = access.Authenticate(tx, token); return })
	return c
}

func signalIn(h *hubtest.Hub, agent string, signals ...string) []string {
	h.T.Helper()
	var out []string
	h.Write(func(tx *store.Tx) error {
		for _, s := range signals {
			state, err := registry.RecordSignal(tx, agent, s)
			if err != nil {
				return err
			}
			out = append(out, state)
		}
		return nil
	})
	return out
}

func presenceOf(h *hubtest.Hub, agent string) (string, error) {
	var p string
	err := h.DB.Read(func(tx *store.Tx) (err error) { p, err = registry.PresenceOf(tx, agent); return })
	return p, err
}

func moves(h *hubtest.Hub, agent string) []string {
	var out []string
	for _, e := range h.Events("agent.presence") {
		if e.Data["agent"] == agent {
			out = append(out, e.Data["presence"].(string))
		}
	}
	return out
}

func newAgent(h *hubtest.Hub, n *int, kind string) string {
	*n++
	agent := fmt.Sprintf("jan/claude-code#%d", *n)
	h.Write(func(tx *store.Tx) error {
		_, err := registry.RegisterAgent(tx, map[string]any{"agent": agent, "owner": "jan", "space": "demo", "kind": kind}, "agent", "")
		return err
	})
	return agent
}

func TestARegisteredTokenSpeaksAsItsOwnAgent(t *testing.T) {
	h := startHub(t)
	token := h.Register("jan", "jan/claude-code#1", "demo", "")
	if c := caller(h, token); *c != (access.Caller{Agent: "jan/claude-code#1", Owner: "jan", Role: "agent", Space: "demo"}) {
		t.Fatal(c)
	}
	if c := caller(h, h.Owner["jan"]); *c != (access.Caller{Agent: "jan", Owner: "jan", Role: "owner"}) {
		t.Fatal(c)
	}
	if caller(h, "pst_forged") != nil {
		t.Fatal("a forged token speaks")
	}
}

func TestTokensAreStoredOnlyAsHashes(t *testing.T) {
	h := startHub(t)
	token := h.Register("jan", "jan/claude-code#1", "", "")
	dump := fmt.Sprint(h.Scalar(`SELECT group_concat(id || card || token_hash, '|') FROM agents`))
	if strings.Contains(dump, token) || strings.Contains(dump, h.Owner["jan"]) {
		t.Fatal("a token is stored in clear")
	}
}

func TestAHostedAgentCardGetsTheHostedRole(t *testing.T) {
	h := startHub(t)
	if c := caller(h, h.Register("jesus", "jesus/grok", "", "hosted_agent")); c.Role != "hosted" {
		t.Fatal(c)
	}
}

func TestAnOwnerRegistersOnlyItsOwnAgents(t *testing.T) {
	h := startHub(t)
	card := M{"agent": "jesus/codex#1", "owner": "jesus", "space": "demo", "kind": "local_harness"}
	if status, body := h.Post("/v1/agents/register", card, h.Owner["jan"]); status != 403 || body["error"] != "forbidden" {
		t.Fatal(status, body)
	}
	card["agent"] = "codex#1"
	if status, body := h.Post("/v1/agents/register", card, h.Owner["jesus"]); status != 400 || body["error"] != "invalid_input" {
		t.Fatal(status, body)
	}
}

func TestRegisteringAgainReplacesTheTokenAndJoinsOnce(t *testing.T) {
	h := startHub(t)
	old := h.Register("jan", "jan/claude-code#1", "", "")
	fresh := h.Register("jan", "jan/claude-code#1", "", "")
	if caller(h, old) != nil || caller(h, fresh).Agent != "jan/claude-code#1" {
		t.Fatal("the old token still works or the new one does not")
	}
	if n := len(h.Events("agent.joined")); n != 1 {
		t.Fatalf("joined %d times", n)
	}
}

func TestAnAgentIDIsOwnerSlashHarnessHashSessionOrOwnerSlashName(t *testing.T) {
	h := startHub(t)
	for agent, want := range map[string]int{"jan/claude-code#9a1": 200, "jan/grok": 200, "jan/": 400, "jan/a b": 400,
		"jan/codex#1/x": 400, "janx/codex#1": 400, "jan/#1": 400} {
		card := M{"agent": agent, "owner": "jan", "space": "demo", "kind": "local_harness"}
		if status, _ := h.Post("/v1/agents/register", card, h.Owner["jan"]); status != want {
			t.Errorf("%s: %d", agent, status)
		}
	}
}

func TestAnAgentCannotTakeTheIDOfAFrontendToken(t *testing.T) {
	h := startHub(t)
	card := M{"agent": "jan/frontend", "owner": "jan", "space": "demo", "kind": "hosted_agent"}
	if status, body := h.Post("/v1/agents/register", card, h.Owner["jan"]); status != 403 || body["error"] != "forbidden" {
		t.Fatal(status, body)
	}
	if caller(h, h.Frontend["jan"]).Role != "frontend" {
		t.Fatal("the frontend token changed")
	}
}

func TestTwoSpellingsOfOneGitRemoteAreOneSpaceAndCredentialsAreDropped(t *testing.T) {
	h := startHub(t)
	for agent, remote := range map[string]string{"jan/claude-code#1": "git@github.com:JCLLobet/Pastor-AI.git",
		"jesus/codex#1": "https://x-access-token:ghp_secret@github.com/jcllobet/pastor-ai/"} {
		owner := strings.Split(agent, "/")[0]
		out := h.OK("/v1/agents/register", M{"agent": agent, "owner": owner, "space": remote, "kind": "local_harness"}, h.Owner[owner])
		if out["space"] != space {
			t.Fatal(out)
		}
	}
	for _, e := range h.Events("agent.joined") {
		if e.Space != space {
			t.Fatal(e)
		}
	}
	dump := fmt.Sprint(h.Scalar(`SELECT group_concat(card, '|') FROM agents`), h.Scalar(`SELECT group_concat(data, '|') FROM events`))
	if strings.Contains(dump, "ghp_secret") {
		t.Fatal("a credential from a remote is stored")
	}
}

func TestAnAgentIDStaysInTheOneRepositoryItFirstRegisteredIn(t *testing.T) {
	h := startHub(t)
	card := M{"agent": "jesus/grok", "owner": "jesus", "space": "one", "kind": "hosted_agent"}
	token := h.Owner["jesus"]
	h.OK("/v1/agents/register", card, token)
	h.OK("/v1/agents/register", card, token)
	card["space"] = "two"
	if status, body := h.Post("/v1/agents/register", card, token); status != 409 || body["error"] != "invalid_state" {
		t.Fatal(status, body)
	}
	card["agent"], card["space"] = "jesus/talk", "network"
	if status, body := h.Post("/v1/agents/register", card, token); status != 400 || body["error"] != "invalid_input" {
		t.Fatal(status, body)
	}
	if joined := h.Events("agent.joined"); len(joined) != 1 || joined[0].Space != "one" {
		t.Fatal(joined)
	}
}

var signalFor = map[string]string{"SESSION_START": "session_start", "PROMPT": "prompt", "TOOL_START": "tool_start",
	"TOOL_END": "tool_end", "TURN_END": "turn_end", "SESSION_END": "session_end", "WEBHOOK_HEALTHY": "webhook_healthy",
	"WAKE": "wake", "RUN_END": "run_end", "WEBHOOK_FAILS_3X": "webhook_fails_3x", "HEARTBEAT": "heartbeat"}

var pathTo = map[string][]string{"offline": nil, "idle": {"session_start"}, "busy_interruptible": {"session_start", "prompt"},
	"busy_uninterruptible": {"session_start", "prompt", "tool_start"}, "asleep": {"webhook_healthy"}}

var presence = chart.Load("presence")

func TestEveryTransitionOnThePresenceChartMovesPresenceAndRecordsIt(t *testing.T) {
	h := startHub(t)
	events := map[string]bool{registry.Timeout: true}
	for e := range signalFor {
		events[e] = true
	}
	for _, moves := range presence.Transitions {
		for e := range moves {
			if !events[e] {
				t.Fatalf("no signal for %s", e)
			}
		}
	}
	n := 0
	for state, transitions := range presence.Transitions {
		for event, target := range transitions {
			clock := hubtest.Clock(t, start)
			agent := newAgent(h, &n, "local_harness")
			signalIn(h, agent, pathTo[state]...)
			if p, _ := presenceOf(h, agent); p != state {
				t.Fatalf("%s: reached %s", state, p)
			}
			before := moves(h, agent)
			if event == registry.Timeout {
				clock.Advance(registry.OfflineAfterMS)
				if err := registry.ExpirePresence(h.DB); err != nil {
					t.Fatal(err)
				}
			} else if got := signalIn(h, agent, signalFor[event]); got[0] != target {
				t.Fatalf("%s %s: %v", state, event, got)
			}
			p, _ := presenceOf(h, agent)
			if want := append(before, target); p != target || !reflect.DeepEqual(moves(h, agent), want) {
				t.Errorf("%s %s: %s %v", state, event, p, moves(h, agent))
			}
			clock.Stop()
		}
	}
}

func TestASignalTheChartDoesNotAllowLeavesPresenceAndRecordsNothing(t *testing.T) {
	h := startHub(t)
	n := 0
	for _, state := range presence.States {
		for signal, event := range registry.Signals {
			if _, ok := presence.Transitions[state][event]; ok {
				continue
			}
			agent := newAgent(h, &n, "local_harness")
			signalIn(h, agent, pathTo[state]...)
			before := moves(h, agent)
			if got := signalIn(h, agent, signal); got[0] != state || !reflect.DeepEqual(moves(h, agent), before) {
				t.Errorf("%s %s: %v", state, signal, got)
			}
		}
	}
}

func TestAnUnknownSignalIsRefused(t *testing.T) {
	h := startHub(t)
	n := 0
	agent := newAgent(h, &n, "local_harness")
	err := h.DB.Write(func(tx *store.Tx) error { _, err := registry.RecordSignal(tx, agent, "sleep"); return err })
	if pe, ok := err.(*platform.Error); !ok || pe.Code != "invalid_input" {
		t.Fatal(err)
	}
	token := h.Register("jan", "jan/codex#1", "", "")
	status, body := h.Post("/v1/agents/signal", M{"signal": "sleep"}, token)
	if status != 400 || !strings.Contains(body["message"].(string), "$.signal") {
		t.Fatal(status, body)
	}
}

func TestOnlyAgentsHavePresence(t *testing.T) {
	h := startHub(t)
	for _, agent := range []string{"jan/claude-code#404", "jan", "jan/frontend"} {
		if _, err := presenceOf(h, agent); err == nil || err.(*platform.Error).Code != "not_found" {
			t.Errorf("%s: %v", agent, err)
		}
	}
}

func TestAnOwnersLiveSessionsAreItsSessionAgentsInTheSpaceThatAreNotOffline(t *testing.T) {
	h := startHub(t)
	clock := hubtest.Clock(t, start)
	n := 0
	older, offline, newer := newAgent(h, &n, "local_harness"), newAgent(h, &n, "local_harness"), newAgent(h, &n, "local_harness")
	for _, agent := range []string{older, newer} {
		clock.Advance(1000)
		signalIn(h, agent, "session_start")
	}
	h.Register("jan", "jan/grok", "", "hosted_agent")
	h.Register("jan", "jan/codex#elsewhere", "other", "")
	h.Register("jesus", "jesus/codex#1", "", "")
	signalIn(h, "jan/grok", "webhook_healthy")
	signalIn(h, "jan/codex#elsewhere", "session_start")
	signalIn(h, "jesus/codex#1", "session_start")
	h.DB.Read(func(tx *store.Tx) error {
		if live, _ := registry.LiveSessions(tx, "jan", "demo"); !reflect.DeepEqual(live, []string{newer, older}) {
			t.Errorf("live %v", live)
		}
		got := map[string]string{}
		all, _ := registry.AgentsIn(tx, "demo")
		for _, a := range all {
			got[a.Agent] = a.Owner + " " + a.Kind + " " + a.Presence
		}
		want := map[string]string{older: "jan local_harness idle", offline: "jan local_harness offline",
			newer: "jan local_harness idle", "jan/grok": "jan hosted_agent asleep", "jesus/codex#1": "jesus local_harness idle"}
		if !reflect.DeepEqual(got, want) {
			t.Errorf("agents in demo %v", got)
		}
		if card, _ := registry.CardOf(tx, "jan/grok"); card["owner"] != "jan" {
			t.Errorf("card %v", card)
		}
		return nil
	})
}

// test_flow_register

func TestASessionRegistersAndEachHookSignalStreamsItsPresence(t *testing.T) {
	h := startHub(t)
	events := h.Stream(h.Frontend["jesus"], "", "")
	if f, ok, _ := events.Next(2 * time.Second); !ok || !f.Ping {
		t.Fatal("no first ping")
	}
	token := h.Register("jan", "jan/claude-code#9a1", space, "")
	joined := events.NextEvent(t, 2*time.Second)
	if joined.Type != "agent.joined" || joined.Actor != "jan/claude-code#9a1" || joined.Space != space {
		t.Fatal(joined)
	}
	for _, step := range [][2]string{{"session_start", "idle"}, {"prompt", "busy_interruptible"},
		{"tool_start", "busy_uninterruptible"}, {"tool_end", "busy_interruptible"}, {"turn_end", "idle"}, {"session_end", "offline"}} {
		status, body := h.Post("/v1/agents/signal", M{"signal": step[0]}, token)
		if status != 200 || !reflect.DeepEqual(body, M{"agent": "jan/claude-code#9a1", "presence": step[1]}) {
			t.Fatal(step, status, body)
		}
		e := events.NextEvent(t, 2*time.Second)
		if e.Type != "agent.presence" || e.Actor != "jan/claude-code#9a1" ||
			!reflect.DeepEqual(e.Data, M{"agent": "jan/claude-code#9a1", "presence": step[1]}) {
			t.Fatal(e)
		}
	}
}

func TestThreeMinutesInsideOneToolStaysBusyUninterruptible(t *testing.T) {
	h := startHub(t)
	clock := hubtest.Clock(t, start)
	token := h.Register("jan", "jan/claude-code#9a1", "", "")
	for _, s := range []string{"session_start", "prompt", "tool_start"} {
		h.OK("/v1/agents/signal", M{"signal": s}, token)
	}
	for second := 1; second <= 180; second++ {
		clock.Advance(1000)
		if second%20 == 0 {
			h.OK("/v1/agents/signal", M{"signal": "heartbeat"}, token)
		}
		h.Tick()
	}
	if p, _ := presenceOf(h, "jan/claude-code#9a1"); p != "busy_uninterruptible" {
		t.Fatal(p)
	}
	if out := h.OK("/v1/agents/signal", M{"signal": "tool_end"}, token); out["presence"] != "busy_interruptible" {
		t.Fatal(out)
	}
}

func TestAReadTokenCannotWrite(t *testing.T) {
	h := startHub(t)
	h.Register("jan", "jan/claude-code#1", "", "")
	frontend := h.Frontend["jan"]
	for path, body := range map[string]M{
		"/v1/agents/register": {"agent": "jan/x", "owner": "jan", "space": "demo", "kind": "local_harness"},
		"/v1/agents/signal":   {"signal": "session_start"}} {
		if status, out := h.Post(path, body, frontend); status != 403 || out["error"] != "forbidden" {
			t.Error(path, status, out)
		}
	}
	if p, _ := presenceOf(h, "jan/claude-code#1"); p != "offline" {
		t.Fatal(p)
	}
}

func TestATokenSpeaksOnlyAsItsOwnAgent(t *testing.T) {
	h := startHub(t)
	mine := h.Register("jesus", "jesus/codex#1", "", "")
	h.Register("jan", "jan/claude-code#1", "", "")
	status, body := h.Post("/v1/agents/signal", M{"signal": "session_start", "agent": "jan/claude-code#1"}, mine)
	if status != 400 || !strings.Contains(body["message"].(string), "$.agent") {
		t.Fatal(status, body)
	}
	if out := h.OK("/v1/agents/signal?agent=jan/claude-code%231", M{"signal": "session_start"}, mine); out["agent"] != "jesus/codex#1" {
		t.Fatal(out)
	}
	if p, _ := presenceOf(h, "jan/claude-code#1"); p != "offline" {
		t.Fatal(p)
	}
	card := M{"agent": "jesus/codex#2", "owner": "jesus", "space": "demo", "kind": "local_harness"}
	if status, _ := h.Post("/v1/agents/register", card, h.Owner["jan"]); status != 403 {
		t.Fatal(status)
	}
	if status, _ := h.Post("/v1/agents/signal", M{"signal": "session_start"}, h.Owner["jesus"]); status != 403 {
		t.Fatal(status)
	}
}

func TestAHostedAgentJoinsAsHostedAndItsPresenceIsTheHubsToMove(t *testing.T) {
	h := startHub(t)
	reach := M{"inbound": []any{"webhook"}, "outbound": []any{"mcp_remote"}, "typical_reply_s": float64(60)}
	card := M{"agent": "jesus/grok", "owner": "jesus", "space": space, "kind": "hosted_agent", "harness": nil,
		"name": "Grok Bot", "reach": reach}
	events := h.Stream(h.Owner["jan"], "", "")
	out := h.OK("/v1/agents/register", card, h.Owner["jesus"])
	joined := events.NextEvent(t, 2*time.Second)
	if joined.Type != "agent.joined" || joined.Data["kind"] != "hosted_agent" || !reflect.DeepEqual(joined.Data["reach"], reach) {
		t.Fatal(joined)
	}
	if status, _ := h.Post("/v1/agents/signal", M{"signal": "session_start"}, out["token"].(string)); status != 403 {
		t.Fatal(status)
	}
}

// test_presence: timeouts, the presence route and usage

type presenceCase struct{ *hubtest.Case }

const (
	jesusAgent = "jesus/claude-code#1"
	janAgent   = "jan/claude-code#1"
)

func newPresenceCase(t *testing.T) *presenceCase {
	c := &presenceCase{hubtest.NewCase(t, start, nil, registry.Register)}
	c.Join(jesusAgent, space, "", true)
	c.Join(janAgent, space, "", true)
	return c
}

func (c *presenceCase) presence(token string) map[string]M {
	status, rows := c.GetList("/v1/presence?space="+space, token)
	if status != 200 {
		c.T.Fatal(status)
	}
	out := map[string]M{}
	for _, r := range rows {
		out[r["handle"].(string)] = r
	}
	return out
}

func (c *presenceCase) state(agent string) any {
	return c.presence(c.Frontend["jesus"])[agent]["state"]
}

func TestAnAgentGoesOffline60SAfterItsLastHeartbeat(t *testing.T) {
	c := newPresenceCase(t)
	c.Tick(40_000)
	c.OK("/v1/agents/signal", M{"signal": "heartbeat"}, c.Tokens[janAgent])
	c.Tick(19_000)
	if c.state(jesusAgent) != "idle" || c.state(janAgent) != "idle" {
		t.Fatal("offline too soon")
	}
	c.Tick(1_000)
	if c.state(jesusAgent) != "offline" || c.state(janAgent) != "idle" {
		t.Fatal(c.state(jesusAgent), c.state(janAgent))
	}
	c.Tick(40_000)
	if c.state(janAgent) != "offline" {
		t.Fatal(c.state(janAgent))
	}
}

func TestAHostedAgentHasNoDaemonAndDoesNotTimeOut(t *testing.T) {
	c := newPresenceCase(t)
	c.Join("jan/grok", space, "hosted_agent", true)
	c.Tick(600_000)
	if c.state("jan/grok") != "closed" {
		t.Fatal(c.state("jan/grok"))
	}
	c.Signal("jan/grok", "wake")
	c.Tick(600_000)
	if c.state("jan/grok") != "busy" {
		t.Fatal(c.state("jan/grok"))
	}
}

func TestPresenceListsEachAgentOfTheSpaceWithItsStateAndLastHeartbeat(t *testing.T) {
	c := newPresenceCase(t)
	c.Tick(5_000)
	c.OK("/v1/agents/signal", M{"signal": "prompt"}, c.Tokens[janAgent])
	c.Register("jesus", "jesus/codex#elsewhere", "github.com/another/repo", "")
	rows := c.presence(c.Frontend["jesus"])
	var names []string
	for n := range rows {
		names = append(names, n)
	}
	sort.Strings(names)
	if !reflect.DeepEqual(names, []string{janAgent, jesusAgent}) {
		t.Fatal(names)
	}
	if want := (M{"handle": jesusAgent, "owner": "jesus", "harness": nil, "state": "idle", "last_seen_ms": float64(start)}); !reflect.DeepEqual(rows[jesusAgent], want) {
		t.Fatal(rows[jesusAgent])
	}
	if rows[janAgent]["state"] != "busy" || rows[janAgent]["last_seen_ms"] != float64(start+5000) {
		t.Fatal(rows[janAgent])
	}
}

func TestAnAgentReadsOnlyItsOwnSpace(t *testing.T) {
	c := newPresenceCase(t)
	if len(c.presence(c.Tokens[janAgent])) != 2 {
		t.Fatal("an agent does not see its own space")
	}
	status, body := c.Get("/v1/presence?space=github.com/another/repo", c.Tokens[janAgent])
	if status != 403 || body["error"] != "forbidden" {
		t.Fatal(status, body)
	}
}

func usagePath(agent string) string { return "/v1/agents/" + url.PathEscape(agent) + "/usage" }

func TestAnAgentOutOfUsageShowsLimitedOnlyItReportsItAndItsResetIsShown(t *testing.T) {
	c := newPresenceCase(t)
	resets := int64(start + 3*3600*1000)
	out := c.OK(usagePath(jesusAgent), M{"state": "limited", "resets_at_ms": resets, "source": "stop_failure"}, c.Tokens[jesusAgent])
	if out["state"] != "limited" {
		t.Fatal(out)
	}
	if row := c.presence(c.Frontend["jesus"])[jesusAgent]; row["state"] != "limited" || row["resets_at_ms"] != float64(resets) {
		t.Fatal(row)
	}
	if status, _ := c.Post(usagePath(jesusAgent), M{"state": "ok", "source": "turn_ok"}, c.Tokens[janAgent]); status != 403 {
		t.Fatal(status)
	}
	c.OK(usagePath(jesusAgent), M{"state": "ok", "source": "turn_ok"}, c.Tokens[jesusAgent])
	if c.state(jesusAgent) != "idle" {
		t.Fatal(c.state(jesusAgent))
	}
}

func TestAResetTimeTooBigToStoreIsRefusedAndOneTooFarAwayIsReadAsUnknown(t *testing.T) {
	c := newPresenceCase(t)
	for _, tc := range []struct {
		resets any
		status int
	}{{1e20, 400}, {int64(1) << 53, 400}, {int64(start + 30*24*3600*1000), 200}} {
		status, out := c.Post(usagePath(jesusAgent), M{"state": "limited", "resets_at_ms": tc.resets, "source": "stop_failure"},
			c.Tokens[jesusAgent])
		if status != tc.status {
			t.Fatal(tc.resets, status, out)
		}
		if r := c.presence(c.Frontend["jesus"])[jesusAgent]["resets_at_ms"]; r != nil {
			t.Fatal(r)
		}
	}
}

func TestEveryMoveOnTheUsageChartFollowsAReport(t *testing.T) {
	c := newPresenceCase(t)
	report := func(state, source string, utilization any) string {
		body := M{"state": state, "source": source}
		if utilization != nil {
			body["utilization"] = utilization
		}
		c.OK(usagePath(janAgent), body, c.Tokens[janAgent])
		return fmt.Sprint(c.Scalar(`SELECT usage FROM agents WHERE id = ?`, janAgent))
	}
	steps := []struct {
		state, source string
		utilization   any
		want          string
	}{
		{"low", "status_line", 0.92, "low"},         // ok WARNING_LINE
		{"ok", "turn_ok", nil, "low"},               // a plain turn does not end low
		{"ok", "status_line", 0.4, "ok"},            // low RESUMED
		{"limited", "stop_failure", nil, "limited"}, // ok HARD_LIMIT
		{"ok", "turn_ok", nil, "ok"},                // limited TURN_OK
		{"low", "codex_rate_limits", 0.95, "low"},
		{"limited", "rate_limit_event", nil, "limited"}, // low HARD_LIMIT
		{"ok", "resumed", nil, "ok"},                    // limited WINDOW_RESETS
		{"limited", "stop_failure", nil, "limited"},
		{"low", "status_line", 0.91, "low"}, // limited WINDOW_RESETS, then WARNING_LINE
	}
	for i, s := range steps {
		if got := report(s.state, s.source, s.utilization); got != s.want {
			t.Fatalf("step %d: %s", i, got)
		}
	}
	if account := c.Scalar(`SELECT state FROM usage_accounts WHERE owner = 'jan'`); account != "low" {
		t.Fatal(account)
	}
}
