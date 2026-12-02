package delivery

import (
	"net/url"
	"reflect"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// test_flow_wake, on the reference's PresenceCase: two live sessions in one repository.

const (
	jesusCC = "jesus/claude-code#1"
	janCC   = "jan/claude-code#1"
)

type wakeCase struct{ *hubtest.Case }

func newWakeCase(t *testing.T) *wakeCase {
	c := &wakeCase{startCase(t)}
	c.Join(jesusCC, space, "", true)
	c.Join(janCC, space, "", true)
	return c
}

func (c *wakeCase) sendTo(to string) M {
	c.T.Helper()
	return c.Send(janCC, []M{agentTo(to)}, "Which test database do the refunds tests use?", M{"act": "ask"})["message"].(M)
}

func (c *wakeCase) next(agent string) M {
	c.T.Helper()
	return c.As(agent).OK("/v1/wakes/next?agent="+url.QueryEscape(agent), nil)
}

func (c *wakeCase) act(agent, wake, verb string) (int, M) {
	return c.As(agent).Post("/v1/wakes/"+wake+"/"+verb, M{})
}

func noticesOf(h *hubtest.Hub, kind string) []hubtest.Logged {
	var out []hubtest.Logged
	for _, e := range h.Events("message.sent") {
		if noticeOf(e) == kind {
			out = append(out, e)
		}
	}
	return out
}

func TestAWakeDeliveredTwiceIsClaimedOnce(t *testing.T) {
	c := newWakeCase(t)
	message := c.sendTo(jesusCC)
	w := c.next(jesusCC)
	hubtest.Eq(t, []any{w["reason"], w["message"]}, []any{"message", message["id"]})
	id := w["wake"].(string)
	for i := 0; i < 2; i++ {
		if status, body := c.act(jesusCC, id, "ack"); status != 200 {
			t.Fatal(status, body)
		}
	}
	if status, _ := c.act(janCC, id, "ack"); status != 404 {
		t.Fatal(status)
	}
	if status, _ := c.Get("/v1/wakes/next?agent="+url.QueryEscape(jesusCC), c.Tokens[janCC]); status != 403 {
		t.Fatal(status)
	}
	status, won := c.act(jesusCC, id, "claim")
	hubtest.Eq(t, []any{status, won["state"], won["deliveries"]}, []any{200, "claimed", 2.0})
	status, lost := c.act(jesusCC, id, "claim")
	hubtest.Eq(t, []any{status, lost["error"]}, []any{409, "claim_lost"})
	if status, _ := c.act(janCC, id, "claim"); status != 404 {
		t.Fatal(status)
	}
}

func TestTheWatcherRedeliversAnUnclaimedWakeThenExpiresItTellingTheOwnerOnce(t *testing.T) {
	c := newWakeCase(t)
	c.sendTo(jesusCC)
	id := c.next(jesusCC)["wake"].(string)
	c.act(jesusCC, id, "ack")
	c.Tick((15*60 + 1) * 1000)
	hubtest.Eq(t, c.next(jesusCC)["wake"], id)
	c.act(jesusCC, id, "ack")
	c.Clock.Advance(60 * 60 * 1000)
	status, refused := c.act(jesusCC, id, "claim")
	hubtest.Eq(t, []any{status, refused}, []any{200, M(nil)})
	if status, body := c.act(jesusCC, id, "ack"); status != 409 || !strings.Contains(body["message"].(string), "expired") {
		t.Fatal(status, body)
	}
	c.Tick(0)
	c.Tick(0)
	told := noticesOf(c.Hub, "wake_expired")
	hubtest.Eq(t, len(told), 1)
	hubtest.Eq(t, []any{told[0].Data["to"], told[0].Data["data"].([]any)[0].(M)["value"].(M)["wake"]},
		[]any{[]any{ownerTo("jesus")}, id})
}

func TestAWakeNobodyTookExpiresAndOneWhoseMessageArrivedIsClaimed(t *testing.T) {
	c := newWakeCase(t)
	c.sendTo(jesusCC)
	first := c.next(jesusCC)["wake"]
	c.Tick(DefaultTTLMS)
	hubtest.Eq(t, c.Scalar(`SELECT state FROM wakes WHERE id = ?`, first), "expired")
	message := c.sendTo(jesusCC)
	c.As(jesusCC).OK("/v1/agents/signal", M{"signal": "heartbeat"})
	c.As(jesusCC).OK("/v1/receipts", M{"message": message["id"], "state": "delivered", "via": "tool_boundary_hook"})
	hubtest.Eq(t, c.Scalar(`SELECT state FROM wakes WHERE message = ?`, message["id"]), "claimed")
	if _, w := c.Get("/v1/wakes/next", c.Tokens[jesusCC]); w != nil {
		t.Fatal("a claimed wake is handed out", w)
	}
}

// test_flow_ask: AskHubTest

const (
	payments    = "github.com/acme/payments"
	ledger      = "github.com/acme/ledger"
	secret      = "github.com/acme/secret"
	askJesus    = "jesus/claude-code#1a2b3c4d"
	askJan      = "jan/claude-code#9f8e7d6c"
	jesusSecret = "jesus/claude-code#5e6f7a8b"
	jesusLedger = "jesus/claude-code#0c1d2e3f"
)

type askCase struct{ *hubtest.Case }

func newAskCase(t *testing.T) *askCase {
	c := &askCase{startCase(t, "jesus", "jan", "kim")}
	c.Join(askJesus, payments, "", false)
	c.Join(askJan, ledger, "", false)
	for _, a := range []string{askJesus, askJan} {
		c.Clock.Advance(1)
		c.Signal(a, "session_start")
	}
	return c
}

func (c *askCase) question(to, repo string, extra M) M {
	q := M{"id": platform.NewID(""), "to": to, "question": "How did you build the retry backoff?"}
	if repo != "" {
		q["repo"] = repo
	}
	for k, v := range extra {
		q[k] = v
	}
	return q
}

func (c *askCase) ask(extra M) M {
	return c.As(askJan).OK("/v1/ask", c.question(askJesus, payments, extra))
}

func (c *askCase) wakeOf(ask any) (string, string) {
	var id, state string
	c.DB.Read(func(tx *store.Tx) error {
		return tx.QueryRow(`SELECT id, state FROM wakes WHERE ask = ?`, ask).Scan(&id, &state)
	})
	return id, state
}

func (c *askCase) receipts(threads ...any) []string {
	var out []string
	c.DB.Read(func(tx *store.Tx) error {
		q := `SELECT r.recipient || ' ' || m.urgency || ' ' || r.state FROM receipts r JOIN messages m ON m.id = r.message
			WHERE m.thread IN (` + strings.TrimSuffix(strings.Repeat("?, ", len(threads)), ", ") + `) ORDER BY r.recipient`
		rows, err := tx.Query(q, threads...)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var s string
			rows.Scan(&s)
			out = append(out, s)
		}
		return nil
	})
	return out
}

func TestAQuestionIsAboutTheRepositoryOfTheAgentThatAnswers(t *testing.T) {
	c := newAskCase(t)
	c.Join("jesus/grok", payments, "hosted_agent", false)
	for _, a := range [][2]string{{"kim/claude-code#1", payments}, {jesusLedger, ledger}, {jesusSecret, secret}} {
		c.Clock.Advance(1)
		c.Join(a[0], a[1], "", true)
	}
	c.Write(func(tx *store.Tx) error {
		steps := []func() (map[string]any, error){
			func() (map[string]any, error) { return network.SetRepos(tx, "jan", []string{payments, ledger}, "test") },
			func() (map[string]any, error) {
				return network.SetRepos(tx, "jesus", []string{payments, secret}, "test")
			},
			func() (map[string]any, error) { return network.Remove(tx, "jesus", "kim") },
			func() (map[string]any, error) { return network.Invite(tx, "jesus", "kim") },
			func() (map[string]any, error) { return network.Join(tx, "kim", "kim") },
			func() (map[string]any, error) { return network.SetRepos(tx, "kim", []string{payments}, "test") },
		}
		for _, s := range steps {
			if _, err := s(); err != nil {
				return err
			}
		}
		return nil
	})
	table := []struct {
		to, repo                 string
		status                   int
		state, asked, space, why string
	}{
		{askJesus, payments, 200, "posted", askJesus, payments, ""},
		{askJesus, "", 200, "posted", askJesus, payments, ""},
		{"jesus", payments, 200, "posted", askJesus, payments, ""},
		{"jesus", "", 200, "refused", jesusLedger, ledger, "jesus cannot read github.com/acme/ledger"},
		{jesusLedger, "", 200, "refused", jesusLedger, ledger, "jesus cannot read github.com/acme/ledger"},
		{"jesus/grok", payments, 200, "refused", "jesus/grok", payments, "jesus/grok has no session on a laptop to fork"},
		{jesusSecret, "", 404, "not_found", "", "", "no agent " + jesusSecret + " you can ask"},
		{"jesus/claude-code#00000000", "", 404, "not_found", "", "", "no agent jesus/claude-code#00000000 you can ask"},
		{"kim/claude-code#1", payments, 404, "not_found", "", "", "no agent kim/claude-code#1 you can ask in github.com/acme/payments"},
		{jesusSecret, payments, 404, "not_found", "", "", "no agent " + jesusSecret + " you can ask in github.com/acme/payments"},
		{"jesus", secret, 404, "not_found", "", "", "jesus has no agent you can ask in github.com/acme/secret"},
		{"jesus", "github.com/acme/third", 404, "not_found", "", "", "jesus has no agent you can ask in github.com/acme/third"},
		{askJan, "", 400, "invalid_input", "", "", "$.to: names the asking agent itself"},
	}
	for _, tc := range table {
		status, shown := c.As(askJan).Post("/v1/ask", c.question(tc.to, tc.repo, nil))
		if status != tc.status {
			t.Fatal(tc.to, tc.repo, status, shown)
		}
		if status != 200 {
			hubtest.Eq(t, []any{shown["error"], shown["message"]}, []any{tc.state, tc.why})
			continue
		}
		var why any
		if tc.why != "" {
			why = tc.why
		}
		hubtest.Eq(t, []any{shown["state"], shown["asked"], shown["space"], shown["reason"]}, []any{tc.state, tc.asked, tc.space, why})
		if id, _ := c.wakeOf(shown["ask"]); (id == "") != (tc.state == "refused") {
			t.Fatal(tc.to, "wake", id)
		}
	}
}

func TestAQuestionWalksToOneAnswerInTheThreadAndTheAskersInbox(t *testing.T) {
	c := newAskCase(t)
	shown := c.ask(nil)
	w := c.As(askJesus).OK("/v1/wakes/next?agent="+url.QueryEscape(askJesus), nil)
	hubtest.Eq(t, []any{w["reason"], w["ask"]}, []any{"ask", shown["ask"]})
	path := "/v1/asks/" + shown["ask"].(string)
	c.As(askJesus).OK("/v1/wakes/"+w["wake"].(string)+"/ack", M{})
	seen := c.As(askJesus).OK(path, nil)
	hubtest.Eq(t, []any{seen["state"], seen["text"]}, []any{"at_daemon", "How did you build the retry backoff?"})
	outsider := c.Register("jesus", jesusLedger, payments, "")
	if status, _ := c.Get(path, outsider); status != 404 {
		t.Fatal(status)
	}
	c.As(askJesus).OK("/v1/wakes/"+w["wake"].(string)+"/claim", M{})
	if status, _ := c.As(askJesus).Post("/v1/wakes/"+w["wake"].(string)+"/claim", M{}); status != 409 {
		t.Fatal(status)
	}
	hubtest.Eq(t, c.As(askJan).OK(path, nil)["state"], "answering")
	c.As(askJesus).OK(path+"/answer", M{"text": "It doubles from 0.5 s to 10 s."})
	status, again := c.As(askJesus).Post(path+"/answer", M{"text": "A second answer."})
	hubtest.Eq(t, []any{status, again["error"]}, []any{409, "invalid_state"})
	hubtest.Eq(t, c.As(askJan).OK(path, nil)["state"], "answered")
	inbox := c.As(askJan).OK("/v1/inbox", M{})["messages"].([]any)
	first := inbox[0].(M)
	hubtest.Eq(t, []any{len(inbox), first["from"], first["data"].([]any)[0].(M)["schema"]}, []any{1, askJesus + " (fork)", "pastor.fork_answer@1"})
	if !strings.Contains(first["framed"].(string), "[fork answer] It doubles from 0.5 s to 10 s.") {
		t.Fatal(first["framed"])
	}
	hubtest.Eq(t, c.Scalar(`SELECT count(*) FROM wakes WHERE agent = ? AND message = ?`, askJan, first["id"]), int64(1))
	shownThread := c.OK("/v1/threads/show", M{"thread": shown["thread"]}, c.Owner["jesus"])
	var texts []any
	for _, m := range shownThread["messages"].([]any) {
		texts = append(texts, m.(M)["text"])
	}
	hubtest.Eq(t, texts, []any{"How did you build the retry backoff?", "[fork answer] It doubles from 0.5 s to 10 s."})
	hubtest.Eq(t, shownThread["thread"].(M)["space"], payments)
}

func TestAQuestionThatEndsUnansweredExpiresAndTellsTheAskingSideOnce(t *testing.T) {
	c := newAskCase(t)
	claim := func(shown M) {
		id, _ := c.wakeOf(shown["ask"])
		c.As(askJesus).OK("/v1/wakes/"+id+"/claim", M{})
	}
	table := []struct {
		name string
		end  func(M)
		why  string
	}{
		{"deadline", func(M) { c.Tick(11_000) }, askJesus + "'s daemon did not take the question before its deadline"},
		{"taken, never started", func(shown M) {
			id, _ := c.wakeOf(shown["ask"])
			c.As(askJesus).OK("/v1/wakes/"+id+"/ack", M{})
			c.Tick(11_000)
		}, askJesus + "'s daemon took the question but started no answer before its deadline"},
		{"fork too slow", func(shown M) { claim(shown); c.Tick(11_000) },
			"the fork of " + askJesus + "'s session did not answer before the deadline"},
		{"fork failed", func(shown M) {
			claim(shown)
			c.As(askJesus).OK("/v1/asks/"+shown["ask"].(string)+"/fail", M{"reason": "the fork ran past its 90 s limit"})
		}, "the fork ran past its 90 s limit"},
		{"out of usage", func(M) {}, "jesus is out of usage, so " + askJesus + " cannot answer now"},
		{"asked owner lost access", func(shown M) {
			claim(shown)
			c.Write(func(tx *store.Tx) error {
				_, err := network.SetRepos(tx, "jesus", []string{ledger}, "test")
				return err
			})
		}, "not answered: jesus cannot read github.com/acme/payments"},
	}
	for _, tc := range table {
		for _, tok := range c.Tokens {
			c.OK("/v1/agents/signal", M{"signal": "heartbeat"}, tok)
		}
		state := "ok"
		if tc.name == "out of usage" {
			state = "limited"
		}
		c.Write(func(tx *store.Tx) error {
			_, err := registry.SetUsage(tx, askJesus, registry.Usage{State: state, Source: "stop_failure"})
			return err
		})
		shown := c.ask(M{"deadline_s": 10})
		tc.end(shown)
		if tc.name != "asked owner lost access" {
			c.Tick(60_000)
		}
		after := c.As(askJan).OK("/v1/asks/"+shown["ask"].(string), nil)
		hubtest.Eq(t, []any{tc.name, after["state"], after["reason"]}, []any{tc.name, "expired", tc.why})
		hubtest.Eq(t, c.receipts(shown["thread"]), []string{"jan low sent", askJan + " normal sent"})
		if tc.name != "out of usage" {
			id, _ := c.wakeOf(shown["ask"])
			if status, claimed := c.As(askJesus).Post("/v1/wakes/"+id+"/claim", M{}); status == 200 && claimed != nil {
				t.Fatal(tc.name, claimed)
			}
		}
	}
}

func TestNothingAboutAQuestionReachesTheAskedWorkingAgent(t *testing.T) {
	c := newAskCase(t)
	answered, answering, posted := c.ask(nil), c.ask(nil), c.ask(nil)
	for _, shown := range []M{answered, answering} {
		id, _ := c.wakeOf(shown["ask"])
		c.As(askJesus).OK("/v1/wakes/"+id+"/claim", M{})
	}
	c.As(askJesus).OK("/v1/asks/"+answered["ask"].(string)+"/answer", M{"text": "It doubles."})
	c.Write(func(tx *store.Tx) error { _, err := network.SetRepos(tx, "jan", []string{ledger}, "test"); return err })
	hubtest.Eq(t, []any{c.Scalar(`SELECT state FROM asks WHERE id = ?`, answering["ask"]), c.Scalar(`SELECT reason FROM asks WHERE id = ?`, answering["ask"])},
		[]any{"expired", "not answered: jan cannot read github.com/acme/payments"})
	if status, _ := c.Get("/v1/asks/"+answered["ask"].(string), c.Tokens[askJan]); status != 403 {
		t.Fatal(status)
	}
	c.Tick(11 * 60_000)
	hubtest.Eq(t, c.Scalar(`SELECT state FROM asks WHERE id = ?`, posted["ask"]), "expired")
	hubtest.Eq(t, c.receipts(answered["thread"], answering["thread"], posted["thread"]), []string{askJan + " normal dropped"})
	hubtest.Eq(t, c.Scalar(`SELECT group_concat(reason) FROM wakes WHERE agent = ?`, askJesus), "ask,ask,ask")
	if box := c.As(askJesus).OK("/v1/inbox", M{})["messages"]; !reflect.DeepEqual(box, []any{}) {
		t.Fatal(box)
	}
}

func TestARetriedAskPostsOneQuestionAndANewIDOrAnEndedOneAsksAgain(t *testing.T) {
	c := newAskCase(t)
	q := M{"to": askJesus, "question": "Which ledger format?"}
	first := c.As(askJan).OK("/v1/ask", q)["ask"]
	retried := c.As(askJan).OK("/v1/ask", q)["ask"]
	other := c.As(askJan).OK("/v1/ask", M{"id": "again", "to": askJesus, "question": "Which ledger format?"})["ask"]
	id, _ := c.wakeOf(first)
	c.As(askJesus).OK("/v1/wakes/"+id+"/claim", M{})
	c.As(askJesus).OK("/v1/asks/"+first.(string)+"/fail", M{"reason": "the fork failed"})
	after := c.As(askJan).OK("/v1/ask", q)["ask"]
	hubtest.Eq(t, []any{first == retried, other == first, after == first || after == other}, []any{true, false, false})
	if status, body := c.As(askJesus).Post("/v1/asks/"+first.(string)+"/fail", M{"reason": "again"}); status != 409 {
		t.Fatal(status, body)
	}
	if status, _ := c.As(askJan).Post("/v1/asks/"+first.(string)+"/answer", M{"text": "x"}); status != 404 {
		t.Fatal(status)
	}
}
