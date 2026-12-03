package delivery

import (
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// test_network: what membership does to messages

const (
	repo       = "github.com/acme/payments"
	otherRepo  = "github.com/acme/ledger"
	netJesus   = "jesus/claude-code#a1"
	netJan     = "jan/claude-code#b1"
	removedKey = "POST-REMOVAL-SECRET-GOAL"
)

type netCase struct{ *hubtest.Case }

func newNetCase(t *testing.T) *netCase { return &netCase{startCase(t, "jesus")} }

func (c *netCase) bringInJan(repos ...string) {
	c.T.Helper()
	if len(repos) == 0 {
		repos = []string{repo}
	}
	c.OK("/v1/network/invite", M{"login": "jan"}, c.Owner["jesus"])
	c.Owner["jan"] = c.OK("/v1/network/join", M{"login": "jan"}, c.Frontend["jesus"])["token"].(string)
	c.OK("/v1/network/access", M{"login": "jan", "repos": repos}, c.Frontend["jesus"])
}

func (c *netCase) agents() {
	c.Join(netJesus, repo, "", false)
	c.Join(netJan, repo, "", false)
}

func (c *netCase) send(sender, to string) (int, M) {
	return c.As(sender).Post("/v1/send", hubtest.Envelope(sender, []M{agentTo(to)}, "Which test database do the refunds tests use?",
		M{"act": "ask"}))
}

func (c *netCase) receiptState(message, recipient any) any {
	return c.Scalar(`SELECT state FROM receipts WHERE message = ? AND recipient = ?`, message, recipient)
}

func (c *netCase) remove(login string) {
	c.OK("/v1/network/remove", M{"login": login}, c.Owner["jesus"])
}

func sentID(c *netCase, status int, body M) string {
	c.T.Helper()
	if status != 200 {
		c.T.Fatal(status, body)
	}
	return body["message"].(M)["id"].(string)
}

func TestARemovedMembersMessageInFlightIsDroppedAtDelivery(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJan, netJesus)
	mid := sentID(c, status, sent)
	c.remove("jan")
	hubtest.Eq(t, len(c.Inbox(netJesus, nil)), 0)
	hubtest.Eq(t, c.receiptState(mid, netJesus), "dropped")
}

func TestARemovedMembersMessageInFlightIsLeftOutOfTheEventStream(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJan, netJesus)
	mid := sentID(c, status, sent)
	c.remove("jan")
	seen, _ := c.Stream(c.Owner["jesus"], "", "").Until()
	removed := false
	for _, e := range seen {
		removed = removed || e.Type == "network.removed"
		if e.Type == "message.sent" && e.Data["id"] == mid {
			t.Fatal("a removed member's message streams")
		}
	}
	if !removed {
		t.Fatal("no network.removed")
	}
}

func TestAMessageSentBeforeARemovalIsDroppedEvenAfterTheMemberRejoins(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJan, netJesus)
	mid := sentID(c, status, sent)
	c.Clock.Advance(1000)
	c.remove("jan")
	c.bringInJan()
	c.agents()
	hubtest.Eq(t, len(c.Inbox(netJesus, nil)), 0)
	hubtest.Eq(t, c.receiptState(mid, netJesus), "dropped")
}

func TestAMessageToARemovedMemberIsDroppedAndTheSenderSeesIt(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJesus, netJan)
	mid := sentID(c, status, sent)
	c.remove("jan")
	hubtest.Eq(t, c.receiptState(mid, netJan), "dropped")
	told := false
	for _, m := range c.Inbox(netJesus, nil) {
		f := m["framed"].(string)
		told = told || (strings.Contains(f, mid) && strings.Contains(f, "jan was removed"))
	}
	if !told {
		t.Fatal("the sender was not told")
	}
}

func TestARemovedMemberIsInvitedAgainAndDeliveryWorks(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	c.remove("jan")
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJesus, netJan)
	mid := sentID(c, status, sent)
	box := c.Inbox(netJan, nil)
	hubtest.Eq(t, []any{len(box), box[0]["id"]}, []any{1, mid})
}

func TestAMessageAboutARepositoryTheRecipientCannotReadIsRefusedWithTheReason(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{otherRepo}}, c.Frontend["jesus"])
	status, body := c.send(netJesus, netJan)
	if status != 403 || !strings.Contains(body["message"].(string), "jan cannot read "+repo) {
		t.Fatal(status, body)
	}
}

func TestAccessLostAfterSendingDropsTheMessageAtDeliveryAndTellsTheSender(t *testing.T) {
	c := newNetCase(t)
	c.bringInJan()
	c.agents()
	status, sent := c.send(netJesus, netJan)
	mid := sentID(c, status, sent)
	c.OK("/v1/network/access", M{"login": "jan", "repos": []string{otherRepo}}, c.Frontend["jesus"])
	hubtest.Eq(t, c.receiptState(mid, netJan), "dropped")
	told := false
	for _, m := range c.Inbox(netJesus, nil) {
		told = told || strings.Contains(m["framed"].(string), "jan cannot read "+repo)
	}
	if !told {
		t.Fatal("the sender was not told")
	}
}

// test_flow_send_message

func TestAQuestionToAnotherOwnerIsDeliveredReadAndAnsweredInOrder(t *testing.T) {
	c := newCase(t)
	asked := M{"id": platform.NewID(""), "from": jesus, "to": []M{ownerTo("jan")}, "act": "ask",
		"text": "Which test database do the refunds tests use? VERIFY-FLOW-1", "urgency": "interrupt"}
	replyID := platform.NewID("")
	events := c.Stream(c.Tokens[jan], "", "")
	stored := c.As(jesus).OK("/v1/send", asked)["message"].(M)
	c.As(jan).OK("/v1/receipts", M{"message": asked["id"], "state": "delivered", "via": "tool_boundary_hook"})
	c.As(jan).OK("/v1/receipts", M{"message": asked["id"], "state": "read"})
	reply := c.As(jan).OK("/v1/send", M{"id": replyID, "from": jan, "to": []M{agentTo(jesus)}, "act": "answer",
		"text": "SQLite in a temp dir", "in_reply_to": asked["id"]})["message"].(M)
	var seen []string
	for len(seen) < 6 {
		e := events.NextEvent(t, 2*time.Second)
		switch {
		case e.Type == "message.sent" && (e.Data["id"] == asked["id"] || e.Data["in_reply_to"] == asked["id"]):
			seen = append(seen, "message.sent "+e.Data["id"].(string))
		case e.Type == "receipt.updated" && e.Data["message"] == asked["id"]:
			via, _ := e.Data["via"].(string)
			seen = append(seen, "receipt.updated "+e.Data["state"].(string)+" "+via)
		}
	}
	hubtest.Eq(t, seen, []string{"message.sent " + asked["id"].(string), "receipt.updated sent ",
		"receipt.updated delivered tool_boundary_hook", "receipt.updated read tool_boundary_hook",
		"message.sent " + replyID, "receipt.updated acked tool_boundary_hook"})
	hubtest.Eq(t, []any{stored["seq"], reply["thread"], reply["seq"]}, []any{1.0, stored["thread"], 2.0})
	shown := c.As(jesus).OK("/v1/threads/show", M{"thread": stored["thread"]})["messages"].([]any)
	hubtest.Eq(t, []any{shown[0].(M)["id"], shown[1].(M)["id"]}, []any{asked["id"], replyID})
}
