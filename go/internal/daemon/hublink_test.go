package daemon

import (
	"net/url"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

func TestTheStreamResumesFromTheLastEventID(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	first := s.sendTo(agent, "one")
	s.queued(str(first["id"]))
	seen := waitFor(t, 8*time.Second, func() (string, bool) {
		events := s.hub.Events()
		last := events[len(events)-1].ID
		return last, s.l.d.state.Cursor() == last
	})
	s.dropStreams()
	second := s.sendTo(agent, "two")
	s.queued(str(second["id"]))
	s.mu.Lock()
	resumed := slices.Contains(s.lastID[1:], seen)
	s.mu.Unlock()
	if !resumed {
		t.Fatalf("no reconnect resumed from %s: %v", seen, s.lastID)
	}
	text := context_(s.postTool("s1"))
	if !strings.Contains(text, str(first["id"])) || !strings.Contains(text, str(second["id"])) {
		t.Fatalf("delivered %q", text)
	}
}

func TestAMalformedEventIsIgnoredAndTheNextOneIsHandled(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	s.l.d.OnEvent(M{"type": "thread.opened", "data": M{"participants": []any{M{"agent": agent}}}})
	s.l.d.OnEvent(M{"type": "message.sent", "data": M{"id": "no-other-fields"}})
	s.l.d.OnEvent(M{"type": "wake.queued", "data": "not an object"})
	sent := s.sendTo(agent, "after the bad events")
	s.queued(str(sent["id"]))
}

func TestASendWhileTheHubIsDownIsKeptAndSentLaterWithTheSameID(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	s.agent("s1", "claude-code")
	s.token("jesus", sender, "demo")
	s.failing("/v1/send", 503)
	status, result := s.l.local("pastor_send", M{"to": "jesus", "text": "kept for later"}, M{"cwd": s.folder})
	if status != 200 || result["queued"] != true {
		t.Fatalf("%d %v", status, result)
	}
	tries := waitFor(t, 8*time.Second, func() ([]hubCall, bool) { c := s.called("/v1/send"); return c, len(c) >= 2 })
	for _, c := range tries {
		if c.Body["id"] != result["id"] {
			t.Fatalf("a retry changed the id: %v", c.Body["id"])
		}
	}
	s.failing("/v1/send", 0)
	eventually(t, 15*time.Second, func() bool {
		return s.hub.Scalar(`SELECT count(*) FROM messages WHERE id = ?`, result["id"]) == int64(1)
	})
	if n := s.hub.Scalar(`SELECT count(*) FROM messages WHERE body LIKE '%kept for later%'`); n != int64(1) {
		t.Fatalf("stored %v times", n)
	}
}

func TestSecretLookingTextIsRedactedBeforeItLeavesTheLaptop(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	s.agent("s1", "claude-code")
	s.token("jesus", sender, "demo")
	status, _ := s.l.local("pastor_send", M{"to": "jesus", "text": "use sk-ant-api03-0123456789abcdefghij and password=hunter2hunter2 for VERIFY-1"},
		M{"cwd": s.folder})
	if status != 200 {
		t.Fatalf("send %d", status)
	}
	text := str(s.called("/v1/send")[0].Body["text"])
	if strings.Contains(text, "sk-ant-api03") || strings.Contains(text, "hunter2") || !strings.Contains(text, "VERIFY-1") {
		t.Fatalf("sent %q", text)
	}
}

func TestATaskClaimSurvivesADaemonRestartAndNeverReachesTheAgent(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	s.agent("s1", "claude-code")
	caller := M{"harness": "claude-code", "session": "s1"}
	status, task := s.l.local("pastor_task", M{"action": "create", "text": "Add the refunds CSV export"}, caller)
	if status != 200 {
		t.Fatalf("create %d %v", status, task)
	}
	status, held := s.l.local("pastor_task", M{"action": "claim", "task": task["id"]}, caller)
	if status != 200 || held["claim"] != nil {
		t.Fatalf("claim %d %v", status, held)
	}
	home := s.l.home
	s.l.close()
	s.l = s.laptop("jan", home, "demo", 1)
	s.postTool("s1")
	if status, answer := s.l.local("pastor_task", M{"action": "renew", "task": task["id"]}, caller); status != 200 {
		t.Fatalf("renew %d %v", status, answer)
	}
	renews := s.called("/v1/tasks/" + str(task["id"]) + "/renew")
	if str(renews[len(renews)-1].Body["claim"]) == "" {
		t.Fatal("renewed without the claim")
	}
}

func TestAfterTheHubWasOutASessionsHeartbeatReachesItBeforeTheQueuedDeliveryReport(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	s.failing("/v1/receipts", 503)
	sent := s.sendTo(agent, "delivered while the hub is out")
	s.queued(str(sent["id"]))
	s.postTool("s1")
	eventually(t, 8*time.Second, func() bool { return len(s.called("/v1/receipts", agent)) > 0 })
	s.failing("/v1/receipts", 0)
	eventually(t, 15*time.Second, func() bool {
		return s.hub.Scalar(`SELECT state FROM receipts WHERE message = ?`, sent["id"]) == "delivered"
	})
	s.mu.Lock()
	var calls []string
	for _, c := range s.calls {
		if c.Agent == agent {
			calls = append(calls, c.Path+" "+str(c.Body["signal"]))
		}
	}
	s.mu.Unlock()
	failed := slices.Index(calls, "/v1/receipts ")
	last := failed
	for i, c := range calls {
		if c == "/v1/receipts " {
			last = i
		}
	}
	if !slices.Contains(calls[failed:last], "/v1/agents/signal heartbeat") {
		t.Fatalf("no heartbeat between the failed and the delivered report: %v", calls[failed:])
	}
}

func TestARestartedDaemonAnnouncesItsOpenIdleSessionAtOnceEvenPast30Minutes(t *testing.T) {
	clock := platform.SetFakeClock(time.Now().UnixMilli())
	defer clock.Stop()
	s := newSession(t, 1)
	s.l.hook("/hook/session", s.body("SessionStart", "s1"), "claude-code", "ppid", strconv.Itoa(os.Getpid()))
	agent := waitFor(t, 8*time.Second, func() (string, bool) { r := s.registered(); return strings.Join(r, ""), len(r) > 0 })
	home := s.l.home
	s.l.close()
	clock.Advance(31 * 60 * 1000)
	before := len(s.signals(agent))
	s.l = s.laptop("jan", home, "demo", 1)
	eventually(t, 8*time.Second, func() bool { return slices.Contains(s.signals(agent)[before:], "session_start") })
}

func TestAJobTheHubKeepsRefusingIsParkedAndTheQueueMovesOn(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	usage := "/v1/agents/" + url.PathEscape(agent) + "/usage"
	s.failing(usage, 500)
	s.l.hook("/hook/session", s.body("StopFailure", "s1", "error", "billing_error"), "claude-code")
	s.l.hook("/hook/session", s.body("UserPromptSubmit", "s1"), "claude-code")
	eventually(t, 15*time.Second, func() bool { return slices.Contains(s.signals(agent), "prompt") })
	if parked, n := s.l.d.hub.Parked(), len(s.called(usage)); parked != 1 || n != jobTries {
		t.Fatalf("parked %d after %d tries", parked, n)
	}
}

func TestARecordWhoseDiffHoldsASecretIsRefusedBeforeItLeavesTheLaptop(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	s.agent("s1", "claude-code")
	caller := M{"harness": "claude-code", "session": "s1"}
	_, task := s.l.local("pastor_task", M{"action": "create", "text": "a task"}, caller)
	s.l.local("pastor_task", M{"action": "claim", "task": task["id"]}, caller)
	diff := "+++ b/settings.py\n+API_KEY = 'sk-ant-api03-0123456789abcdefghij'\n"
	status, answer := s.l.local("pastor_task", M{"action": "checkin", "task": task["id"], "record": M{"diff": diff, "withheld": []any{}}}, caller)
	if status != 400 || answer["error"] != "invalid_input" || !strings.Contains(str(answer["hint"]), "withheld") {
		t.Fatalf("%d %v", status, answer)
	}
	if n := len(s.called("/v1/tasks/" + str(task["id"]) + "/records")); n != 0 {
		t.Fatalf("%d records reached the hub", n)
	}
}

type negotiated struct {
	mu    sync.Mutex
	calls []M
	reply M
}

func (n *negotiated) next(decision, context M) (M, error) {
	n.mu.Lock()
	defer n.mu.Unlock()
	n.calls = append(n.calls, M{"decision": decision, "context": context})
	return n.reply, nil
}

func (n *negotiated) seen() []M {
	n.mu.Lock()
	defer n.mu.Unlock()
	return append([]M{}, n.calls...)
}

func TestTheNegotiatorAnswersADecisionAsThePartySession(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	n := &negotiated{reply: M{"to": []any{M{"kind": "thread", "id": "t_1"}}, "act": "share_context", "thread": "t_1",
		"text": "Jan wants refund() unchanged. token ghp_0123456789abcdefghijABCDEF"}}
	s.l.d.SetNegotiator(n.next)
	decision := M{"id": "d_1", "thread": "t_1", "phase": "context", "standing": []any{agent, sender}}
	s.l.d.OnEvent(M{"type": "decision.opened", "data": decision, "actor": sender, "thread": "t_1"})
	sent := waitFor(t, 8*time.Second, func() ([]hubCall, bool) { c := s.called("/v1/decide"); return c, len(c) > 0 })[0]
	if obj(n.seen()[0]["context"])["agent"] != agent || sent.Agent != agent || sent.Body["from"] != agent ||
		strings.Contains(str(sent.Body["text"]), "ghp_") {
		t.Fatalf("decided %v as %s", sent.Body, sent.Agent)
	}
}

func TestADecisionTheSessionOpenedItselfIsNotAnsweredButItsOwnActGetsOneMoreTurn(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	n := &negotiated{}
	s.l.d.SetNegotiator(n.next)
	s.l.d.OnEvent(M{"type": "decision.opened", "data": M{"id": "d_2", "thread": "t_2", "phase": "open", "standing": []any{agent}},
		"actor": agent, "thread": "t_2"})
	time.Sleep(300 * time.Millisecond)
	if len(n.seen()) != 0 {
		t.Fatal("answered its own decision")
	}
	s.l.d.OnEvent(M{"type": "decision.act", "data": M{"id": "d_7", "thread": "t_7", "phase": "resolving", "mode": "first_come",
		"standing": []any{agent, sender}, "act": "adopt"}, "actor": agent, "thread": "t_7"})
	eventually(t, 8*time.Second, func() bool { return len(n.seen()) == 1 })
}

func TestTheNegotiatorReadsTheThreadAsTheSessionAndActsWhenTheHubCannotShowIt(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	n := &negotiated{reply: M{"to": []any{M{"kind": "thread", "id": "t_4"}}, "act": "share_context", "thread": "t_4", "text": "Jan's context"}}
	s.l.d.SetNegotiator(n.next)
	s.failing("/v1/threads/show", 500)
	s.l.d.OnEvent(M{"type": "decision.opened", "data": M{"id": "d_4", "thread": "t_4", "phase": "context",
		"standing": []any{agent, sender}}, "thread": "t_4"})
	sent := waitFor(t, 8*time.Second, func() ([]hubCall, bool) { c := s.called("/v1/decide"); return c, len(c) > 0 })[0]
	shows := s.called("/v1/threads/show")
	if len(shows) != 1 || shows[0].Agent != agent || shows[0].Body["thread"] != "t_4" {
		t.Fatalf("shows %v", shows)
	}
	if obj(n.seen()[0]["context"])["thread"] != nil || sent.Body["act"] != "share_context" {
		t.Fatalf("decided %v", sent.Body)
	}
}

func TestCredentialsInsideAnActsDataAndAProposalAreRedactedToo(t *testing.T) {
	t.Parallel()
	s := newSession(t, 1)
	agent := s.agent("s1", "claude-code")
	n := &negotiated{reply: M{"to": []any{M{"kind": "thread", "id": "t_5"}}, "act": "propose", "thread": "t_5", "text": "Split the export.",
		"data": []any{M{"schema": "plan@1", "value": M{"steps": []any{M{"step": 1, "agent": agent,
			"does": "push with token ghp_0123456789abcdefghijABCDEF, VERIFY-2"}}}}}}}
	s.l.d.SetNegotiator(n.next)
	s.l.d.OnEvent(M{"type": "decision.act", "data": M{"id": "d_5", "thread": "t_5", "phase": "resolving",
		"standing": []any{agent, sender}, "act": "share_context"}, "actor": sender, "thread": "t_5"})
	sent := waitFor(t, 8*time.Second, func() ([]hubCall, bool) { c := s.called("/v1/decide"); return c, len(c) > 0 })[0]
	step := obj(list(obj(obj(list(sent.Body["data"])[0])["value"])["steps"])[0])
	if strings.Contains(str(step["does"]), "ghp_") || !strings.Contains(str(step["does"]), "VERIFY-2") || step["agent"] != agent {
		t.Fatalf("step %v", step)
	}
	status, _ := s.l.local("pastor_decide", M{"thread": "t_6", "act": "propose", "text": "plan", "proposal": M{
		"steps": []any{M{"step": 1, "agent": agent, "does": "use sk-ant-api03-0123456789abcdefghij for VERIFY-3"}}}}, M{"cwd": s.folder})
	calls := s.called("/v1/decide")
	does := str(obj(list(obj(obj(list(calls[len(calls)-1].Body["data"])[0])["value"])["steps"])[0])["does"])
	if strings.Contains(does, "sk-ant-api03") || !strings.Contains(does, "VERIFY-3") {
		t.Fatalf("%d sent %q", status, does)
	}
}
