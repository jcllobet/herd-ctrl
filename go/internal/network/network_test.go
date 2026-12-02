package network

import (
	"reflect"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = hubtest.M

const (
	repo   = "github.com/acme/payments"
	other  = "github.com/acme/ledger"
	jan    = "jan/claude-code#b1"
	dayMS  = 24 * 60 * 60 * 1000
	startT = 1_800_000_000_000
)

func TestMain(m *testing.M) { hubtest.CoverCharts(m, "member") }

type netCase struct {
	*hubtest.Hub
	frontend string
}

func newNet(t *testing.T) *netCase {
	h := hubtest.Start(t, []string{"jesus"}, registry.Register, Register)
	return &netCase{h, h.Frontend["jesus"]}
}

func (c *netCase) invite(login, token string) (int, M) {
	if token == "" {
		token = c.Owner["jesus"]
	}
	return c.Post("/v1/network/invite", M{"login": login}, token)
}

func (c *netCase) join(login string) (int, M) {
	status, body := c.Post("/v1/network/join", M{"login": login}, c.frontend)
	if status == 200 {
		c.Owner[login] = body["token"].(string)
	}
	return status, body
}

func (c *netCase) access(login string, repos ...string) (int, M) {
	return c.Post("/v1/network/access", M{"login": login, "repos": repos}, c.frontend)
}

func (c *netCase) remove(login string) (int, M) {
	return c.Post("/v1/network/remove", M{"login": login}, c.Owner["jesus"])
}

func (c *netCase) network(token string) map[string]M {
	if token == "" {
		token = c.Owner["jesus"]
	}
	status, rows := c.GetList("/v1/network", token)
	if status != 200 {
		c.T.Fatal(status)
	}
	out := map[string]M{}
	for _, r := range rows {
		out[r["login"].(string)] = r
	}
	return out
}

func (c *netCase) bringInJan(repos ...string) {
	c.T.Helper()
	if len(repos) == 0 {
		repos = []string{repo}
	}
	for _, step := range []func() (int, M){
		func() (int, M) { return c.invite("jan", "") }, func() (int, M) { return c.join("jan") },
		func() (int, M) { return c.access("jan", repos...) }} {
		if status, body := step(); status != 200 {
			c.T.Fatal(status, body)
		}
	}
}

func TestAMemberInvitesAndThePersonJoinsWithAnOwnerToken(t *testing.T) {
	c := newNet(t)
	status, invited := c.invite("jan", "")
	if status != 200 || invited["login"] != "jan" || invited["state"] != "invited" {
		t.Fatal(status, invited)
	}
	if c.network("")["jan"]["state"] != "invited" {
		t.Fatal("not listed as invited")
	}
	status, joined := c.join("jan")
	if status != 200 || joined["state"] != "member" {
		t.Fatal(status, joined)
	}
	if c.network(joined["token"].(string))["jan"]["state"] != "member" {
		t.Fatal("the new owner token does not read the network")
	}
}

func TestEachChangeStreamsANetworkEvent(t *testing.T) {
	c := newNet(t)
	events := c.Stream(c.frontend, "", "")
	c.bringInJan()
	c.remove("jan")
	var got [][3]any
	for i := 0; i < 4; i++ {
		e := events.NextEvent(t, 2*time.Second)
		got = append(got, [3]any{e.Type, e.Data["login"], e.Space})
	}
	want := [][3]any{{"network.invited", "jan", "network"}, {"network.joined", "jan", "network"},
		{"network.access", "jan", "network"}, {"network.removed", "jan", "network"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatal(got)
	}
}

func TestAPersonWithoutAnInviteCannotJoin(t *testing.T) {
	c := newNet(t)
	if status, body := c.join("eve"); status != 403 || body["error"] != "forbidden" {
		t.Fatal(status, body)
	}
	if _, ok := c.network("")["eve"]; ok {
		t.Fatal("eve is listed")
	}
}

func TestAnInviteExpiresAfterSevenDaysAndANewInviteRenewsIt(t *testing.T) {
	clock := hubtest.Clock(t, startT)
	c := newNet(t)
	c.invite("jan", "")
	clock.Advance(7*dayMS + 1)
	if status, _ := c.join("jan"); status != 403 {
		t.Fatal(status)
	}
	c.invite("jan", "")
	if status, body := c.join("jan"); status != 200 {
		t.Fatal(status, body)
	}
}

func TestOnlyAMemberInvitesOrRemoves(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	agent := c.Register("jan", jan, repo, "")
	if status, _ := c.invite("eve", agent); status != 403 {
		t.Fatal(status)
	}
	if status, _ := c.Post("/v1/network/remove", M{"login": "jesus"}, agent); status != 403 {
		t.Fatal(status)
	}
	if status, body := c.invite("eve", c.Owner["jan"]); status != 200 {
		t.Fatal(status, body)
	}
}

func TestATokenWhosePersonIsNotAMemberIsRefused(t *testing.T) {
	c := newNet(t)
	var eve string
	c.Write(func(tx *store.Tx) (err error) {
		eve, err = registry.RegisterAgent(tx, map[string]any{"agent": "eve", "owner": "eve", "kind": "human"}, "owner", "")
		return
	})
	if status, body := c.Get("/v1/network", eve); status != 403 || body["error"] != "forbidden" {
		t.Fatal(status, body)
	}
	card := M{"agent": "eve/claude-code#e1", "owner": "eve", "space": repo, "kind": "local_harness"}
	if status, _ := c.Post("/v1/agents/register", card, eve); status != 403 {
		t.Fatal(status)
	}
}

func TestRemovingAMemberRevokesTheirTokensAndAgents(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	agent := c.Register("jan", jan, repo, "")
	status, body := c.remove("jan")
	if status != 200 || body["state"] != "removed" || !reflect.DeepEqual(body["agents"], []any{jan}) {
		t.Fatal(status, body)
	}
	if status, _ := c.Get("/v1/network", c.Owner["jan"]); status != 401 {
		t.Fatal(status)
	}
	if status, _ := c.Post("/v1/agents/signal", M{"signal": "heartbeat"}, agent); status != 401 {
		t.Fatal(status)
	}
	if got := c.network("")["jan"]; !reflect.DeepEqual(got, M{"login": "jan", "state": "removed", "agents": []any{}, "repos": []any{}}) {
		t.Fatal(got)
	}
}

func TestTheLastMemberCannotBeRemoved(t *testing.T) {
	c := newNet(t)
	if status, body := c.remove("jesus"); status != 409 || body["error"] != "invalid_state" {
		t.Fatal(status, body)
	}
	if c.network("")["jesus"]["state"] != "member" {
		t.Fatal("jesus is no longer a member")
	}
}

func TestARemovedMemberIsInvitedAgainAndJoins(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	c.remove("jan")
	c.bringInJan()
	if c.network("")["jan"]["state"] != "member" {
		t.Fatal(c.network("")["jan"])
	}
	if status, _ := c.GetList("/v1/network", c.Owner["jan"]); status != 200 {
		t.Fatal("the rejoined owner token is refused")
	}
}

func TestInvitingOrRemovingSomeoneInTheWrongStateIsRefused(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	if status, body := c.invite("jan", ""); status != 409 || body["error"] != "invalid_state" {
		t.Fatal(status, body)
	}
	if status, body := c.remove("eve"); status != 409 || body["error"] != "invalid_state" {
		t.Fatal(status, body)
	}
	if status, body := c.access("eve", repo); status != 409 || body["error"] != "invalid_state" {
		t.Fatal(status, body)
	}
}

func TestAFoundingOwnerReadsEveryRepositoryAndIsFoundedOnce(t *testing.T) {
	c := newNet(t)
	c.Write(func(tx *store.Tx) error {
		if err := access.Found(tx, "kim"); err != nil {
			return err
		}
		return access.Found(tx, "kim")
	})
	if got := c.network("")["kim"]; got["state"] != "member" || !reflect.DeepEqual(got["repos"], []any{"*"}) {
		t.Fatal(got)
	}
}

func TestARemovedMembersOpenStreamsEndAndNothingMoreReachesThem(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	agent := c.Register("jan", jan, repo, "")
	owner, agentStream := c.Stream(c.Owner["jan"], "", ""), c.Stream(agent, "", "")
	for _, s := range []*hubtest.Stream{owner, agentStream} {
		if f, ok, _ := s.Next(2 * time.Second); !ok || !f.Ping {
			t.Fatal("no first ping")
		}
	}
	if status, _ := c.remove("jan"); status != 200 {
		t.Fatal(status)
	}
	c.Register("jesus", "jesus/claude-code#a1", repo, "")
	for name, s := range map[string]*hubtest.Stream{"owner": owner, "agent": agentStream} {
		seen, ended := s.Until()
		if !ended {
			t.Errorf("jan's %s stream is still open after his removal", name)
		}
		for _, e := range seen {
			if e.Actor == "jesus/claude-code#a1" {
				t.Errorf("jan's %s stream saw %v", name, e)
			}
		}
	}
}

func TestAMemberWhoLosesAccessSeesNoMoreEventsOfThatRepository(t *testing.T) {
	c := newNet(t)
	c.bringInJan(repo, other)
	token := c.Owner["jan"]
	everything, payments := c.Stream(token, "", ""), c.Stream(token, "", repo)
	everything.Next(2 * time.Second)
	payments.Next(2 * time.Second)
	if status, _ := c.access("jan", other); status != 200 {
		t.Fatal(status)
	}
	c.Register("jesus", "jesus/claude-code#a1", repo, "")
	c.Register("jesus", "jesus/claude-code#l1", other, "")
	all, _ := everything.Until()
	paymentsSeen, ended := payments.Until()
	if !ended {
		t.Fatal("the stream about the repository jan lost is still open")
	}
	var after []string
	cut := false
	for _, e := range all {
		if cut {
			after = append(after, e.Type+" "+e.Space)
		}
		if e.Type == "network.access" && reflect.DeepEqual(e.Data["repos"], []any{other}) {
			cut = true
		}
	}
	if !reflect.DeepEqual(after, []string{"agent.joined " + other}) {
		t.Fatal(after)
	}
	for _, e := range paymentsSeen {
		if e.Type == "agent.joined" {
			t.Fatal(e)
		}
	}
}

func TestOnlyTheFrontendJoinsPeopleAndSetsTheirAccess(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	c.invite("eve", "")
	agent := c.Register("jan", jan, repo, "")
	for _, token := range []string{c.Owner["jesus"], c.Owner["jan"], agent} {
		if status, _ := c.Post("/v1/network/join", M{"login": "eve"}, token); status != 403 {
			t.Fatal(status)
		}
		if status, _ := c.Post("/v1/network/access", M{"login": "jan", "repos": []string{"*"}}, token); status != 403 {
			t.Fatal(status)
		}
	}
	if c.network("")["eve"]["state"] != "invited" || !reflect.DeepEqual(c.network("")["jan"]["repos"], []any{repo}) {
		t.Fatal(c.network(""))
	}
}

func TestTheHubsOwnNameCannotBeInvited(t *testing.T) {
	c := newNet(t)
	if status, body := c.invite("hub", ""); status != 400 || body["error"] != "invalid_input" {
		t.Fatal(status, body)
	}
}

func TestTheNetworkListsMembersWithTheirAgentsAndRepositories(t *testing.T) {
	c := newNet(t)
	c.bringInJan(other, "https://github.com/Acme/Payments.git")
	c.Write(func(tx *store.Tx) error {
		_, err := registry.RegisterAgent(tx, map[string]any{"agent": jan, "owner": "jan", "space": repo,
			"kind": "local_harness", "harness": "claude-code"}, "agent", "")
		return err
	})
	rows := c.network(c.frontend)
	want := M{"login": "jan", "state": "member", "agents": []any{M{"handle": jan, "harness": "claude-code"}},
		"repos": []any{other, repo}}
	if !reflect.DeepEqual(rows["jan"], want) {
		t.Fatal(rows["jan"])
	}
	if !reflect.DeepEqual(rows["jesus"]["repos"], []any{"*"}) {
		t.Fatal(rows["jesus"])
	}
}

// network/sharing.py

func TestTokenSharingIsSetByAPersonAndStreamsToEveryMember(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	agent := c.Register("jan", jan, repo, "")
	if got := c.OK("/v1/network/settings", nil, agent); got["token_sharing"] != "off" || got["changed_by"] != nil {
		t.Fatal(got)
	}
	if status, _ := c.Put("/v1/network/settings", M{"token_sharing": "on"}, agent); status != 403 {
		t.Fatal(status)
	}
	if status, _ := c.Put("/v1/network/settings", M{"token_sharing": "on", "by": "jesus"}, c.Owner["jan"]); status != 403 {
		t.Fatal(status)
	}
	status, set := c.Put("/v1/network/settings", M{"token_sharing": "on", "by": "jan"}, c.Owner["jan"])
	if status != 200 || set["changed_by"] != "jan" {
		t.Fatal(status, set)
	}
	if got := c.OK("/v1/network/settings", nil, c.Owner["jesus"]); got["token_sharing"] != "on" {
		t.Fatal(got)
	}
	if e := c.Events("network.sharing"); len(e) != 1 || e[0].Space != "network" || e[0].Data["token_sharing"] != "on" {
		t.Fatal(e)
	}
}

func TestHandoffTermsChangeOnlyWhatIsNamedAndAreEachPersonsOwn(t *testing.T) {
	c := newNet(t)
	c.bringInJan()
	defaults := M{"login": "jan", "take": "off", "give": "window", "window_s": float64(120), "repos": "*",
		"at_once": float64(1), "daily": float64(3), "reserve": 0.5, "quiet_hours": nil, "sessions": "off"}
	if got := c.OK("/v1/network/me/handoffs", nil, c.Owner["jan"]); !reflect.DeepEqual(got, defaults) {
		t.Fatal(got)
	}
	quiet := M{"from": "22:00", "to": "07:00", "tz": "Europe/Madrid"}
	status, got := c.Put("/v1/network/me/handoffs", M{"take": "on", "repos": []string{repo, other, repo}, "quiet_hours": quiet},
		c.Owner["jan"])
	if status != 200 || got["take"] != "on" || got["give"] != "window" || !reflect.DeepEqual(got["repos"], []any{other, repo}) ||
		!reflect.DeepEqual(got["quiet_hours"], quiet) {
		t.Fatal(status, got)
	}
	if mine := c.OK("/v1/network/me/handoffs", nil, c.Owner["jesus"]); !reflect.DeepEqual(mine["take"], "off") {
		t.Fatal(mine)
	}
	for _, body := range []M{{"repos": "some"}, {"quiet_hours": M{"from": "25:00", "to": "07:00", "tz": "UTC"}},
		{"quiet_hours": M{"from": "22:00", "to": "07:00", "tz": "Mars/Olympus"}}, {"reserve": 1.5}} {
		if status, out := c.Put("/v1/network/me/handoffs", body, c.Owner["jan"]); status != 400 || out["error"] != "invalid_input" {
			t.Error(body, status, out)
		}
	}
	if status, _ := c.Put("/v1/network/me/handoffs", M{"by": "jesus"}, c.Owner["jan"]); status != 403 {
		t.Fatal(status)
	}
	if got := c.OK("/v1/network/me/handoffs", nil, c.Owner["jan"]); got["take"] != "on" {
		t.Fatal("a refused change was kept", got)
	}
}

func TestQuietHoursWrapPastMidnight(t *testing.T) {
	q := &QuietHours{From: "22:00", To: "07:00", TZ: "UTC"}
	for at, want := range map[string]bool{"23:30": true, "03:00": true, "07:00": false, "12:00": false, "22:00": true} {
		ts, _ := time.Parse("2006-01-02 15:04", "2026-11-27 "+at)
		if got, err := Quiet(q, ts.UnixMilli()); err != nil || got != want {
			t.Errorf("%s: %v %v", at, got, err)
		}
	}
}
