// Package webhooks wakes hosted agents: a signed POST that carries only ids, so a hosted agent reads the
// messages themselves over the API, and three failures in a row take it offline.
package webhooks

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"crypto/tls"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	ReplayWindowMS = 5 * 60 * 1000
	DebounceMS     = 10 * 1000
	timeout        = 5 * time.Second
	maxAnswer      = 64 * 1024

	instructions = "Call pastor_inbox on the Pastor MCP server, then answer with pastor_send or pastor_decide. " +
		"Call pastor_inbox again before you stop: an empty inbox ends your run."
	nudgeInstructions = "A reply you owe is past its deadline. " + instructions
	pingInstructions  = "Pastor is checking this webhook: there is nothing to read. Answer 2xx and do nothing else."
)

// BackoffMS are the waits before the second and third attempt; a third failure takes the agent offline.
var BackoffMS = []int64{2_000, 10_000}

// Sign is the signature header value: HMAC-SHA256 of "<ms>.<body>" under the webhook's secret.
func Sign(secret string, timestampMS int64, body []byte) string {
	mac := hmac.New(sha256.New, []byte(secret))
	fmt.Fprintf(mac, "%d.", timestampMS)
	mac.Write(body)
	return "sha256=" + hex.EncodeToString(mac.Sum(nil))
}

// Verify is what a hosted agent runs on each wake: the signature must match and be at most five minutes old.
func Verify(secret, timestamp, signature string, body []byte, nowMS int64) error {
	stamp, err := strconv.ParseInt(timestamp, 10, 64)
	if err != nil || stamp < 0 || strings.TrimLeft(timestamp, "0123456789") != "" {
		return platform.Errorf("unauthorized", "Send the timestamp the signature was made with.",
			"X-Pastor-Timestamp is not a time in milliseconds")
	}
	if !hmac.Equal([]byte(Sign(secret, stamp, body)), []byte(signature)) {
		return platform.Errorf("unauthorized", `Sign "<ms>.<body>" with the webhook's secret.`, "the signature does not match the body")
	}
	if d := nowMS - stamp; d > ReplayWindowMS || d < -ReplayWindowMS {
		return platform.Errorf("unauthorized", "A replayed wake is refused; the hub sends a fresh one.",
			"the wake was signed more than 5 minutes from now")
	}
	return nil
}

type target struct {
	url     *url.URL
	address string // the resolved address the connection is pinned to
}

var sharedSpace = netip.MustParsePrefix("100.64.0.0/10")

// reachable says whether wakes may go to an address: loopback and public ones always, link-local,
// multicast and unspecified never, and private networks only with PASTOR_WEBHOOK_PRIVATE=allow.
func reachable(a netip.Addr) bool {
	a = a.Unmap()
	switch {
	case a.IsLoopback():
		return true
	case a.IsLinkLocalUnicast() || a.IsLinkLocalMulticast() || a.IsMulticast() || a.IsUnspecified():
		return false
	case a.IsGlobalUnicast() && !a.IsPrivate() && !sharedSpace.Contains(a):
		return true
	}
	return os.Getenv("PASTOR_WEBHOOK_PRIVATE") == "allow"
}

func resolve(raw string) (*target, error) {
	u, err := url.Parse(raw)
	bad := err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Hostname() == "" ||
		strings.IndexFunc(raw, func(r rune) bool { return r <= 32 }) >= 0
	if bad {
		return nil, platform.Errorf("invalid_input", "Use the URL of the hosted agent's webhook, such as https://example.com/pastor.",
			"$.url: must be an http or https URL with a host")
	}
	if u.User != nil {
		return nil, platform.Errorf("invalid_input", "The signature authenticates the hub; put any token of your own in the path or query.",
			"$.url: credentials in the URL are never sent")
	}
	port := u.Port()
	if port == "" {
		port = map[string]string{"http": "80", "https": "443"}[u.Scheme]
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	found, err := net.DefaultResolver.LookupNetIP(ctx, "ip", u.Hostname())
	if err != nil || len(found) == 0 {
		return nil, platform.Errorf("invalid_input", "Check the host name and port.", "$.url: %s cannot be reached: %v", u.Hostname(), err)
	}
	for _, a := range found {
		if !reachable(a) {
			return nil, platform.Errorf("forbidden", "Use a public address, or this machine for a local stand-in. A private network "+
				"needs PASTOR_WEBHOOK_PRIVATE=allow on the hub; link-local addresses are always refused.",
				"$.url: %s resolves to %s, which wakes never reach", u.Hostname(), a.Unmap())
		}
	}
	return &target{url: u, address: net.JoinHostPort(found[0].Unmap().String(), port)}, nil
}

// Wake is the body of a wake, as wake@1: ids only, never message text.
type Wake struct {
	Event        string   `json:"event"`
	Agent        string   `json:"agent"`
	Threads      []string `json:"threads"`
	Messages     []string `json:"messages"`
	ReplyByMS    *int64   `json:"reply_by_ms"`
	Instructions string   `json:"instructions"`
}

// post sends one signed wake to the address the URL resolved to, and says why it failed, or "".
func post(rawURL, secret string, w Wake) string {
	body, _ := json.Marshal(w)
	if err := contract.Parse("wake@1", body, nil); err != nil {
		return fmt.Sprintf("the hub built a wake that does not match wake@1: %v", err)
	}
	to, err := resolve(rawURL)
	if err != nil {
		var pe *platform.Error
		errors.As(err, &pe)
		return pe.Message
	}
	dialer := &net.Dialer{Timeout: timeout}
	client := &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, network, _ string) (net.Conn, error) {
				return dialer.DialContext(ctx, network, to.address)
			},
			TLSClientConfig:   &tls.Config{ServerName: to.url.Hostname()},
			Proxy:             nil,
			DisableKeepAlives: true,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	stamp := platform.NowMS()
	req, _ := http.NewRequest("POST", to.url.String(), bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "pastor-hub")
	req.Header.Set("X-Pastor-Timestamp", strconv.FormatInt(stamp, 10))
	req.Header.Set("X-Pastor-Signature", Sign(secret, stamp, body))
	resp, err := client.Do(req)
	if err != nil {
		return platform.Truncate(err.Error(), 200)
	}
	defer resp.Body.Close()
	io.Copy(io.Discard, io.LimitReader(resp.Body, maxAnswer))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Sprintf("the webhook answered %d", resp.StatusCode)
	}
	return ""
}

func wakeOf(agent string, threads, messages []string, replyBy *int64, text string) Wake {
	if threads == nil {
		threads = []string{}
	}
	if messages == nil {
		messages = []string{}
	}
	return Wake{"pastor.wake", agent, threads, messages, replyBy, text}
}

// gather turns the mail waiting for each awake hosted agent into one pending post per thread: new messages
// join a post not sent yet, and a thread just woken waits out the debounce.
func gather(tx *store.Tx, now int64) error {
	waiting, err := delivery.AwaitingHosted(tx)
	if err != nil {
		return err
	}
	woke, err := tx.Strings(`SELECT id FROM agents WHERE role = 'hosted' AND presence <> ? AND webhook_url IS NOT NULL`, registry.Offline)
	if err != nil {
		return err
	}
	for _, w := range waiting {
		if !slices.Contains(woke, w.Agent) {
			continue
		}
		rows, err := tx.Query(`SELECT id, messages, outcome, done_ms FROM webhook_posts WHERE agent = ? AND thread = ?`, w.Agent, w.Thread)
		if err != nil {
			return err
		}
		woken := map[string]bool{}
		pending := int64(-1)
		var pendingMessages []string
		var last *int64
		for rows.Next() {
			var id int64
			var messages string
			var outcome sql.NullString
			var done sql.NullInt64
			if err := rows.Scan(&id, &messages, &outcome, &done); err != nil {
				rows.Close()
				return err
			}
			var ids []string
			json.Unmarshal([]byte(messages), &ids)
			switch {
			case outcome.String == "sent":
				for _, m := range ids {
					woken[m] = true
				}
				if last == nil || done.Int64 > *last {
					last = &done.Int64
				}
			case !outcome.Valid:
				pending, pendingMessages = id, ids
			}
		}
		rows.Close()
		var fresh []string
		for _, m := range w.Messages {
			if !woken[m] {
				fresh = append(fresh, m)
			}
		}
		if len(fresh) == 0 {
			continue
		}
		if pending >= 0 {
			merged := pendingMessages
			for _, m := range fresh {
				if !slices.Contains(merged, m) {
					merged = append(merged, m)
				}
			}
			raw, _ := json.Marshal(merged)
			if _, err := tx.Exec(`UPDATE webhook_posts SET messages = ?, reply_by_ms = ?, nudge = ? WHERE id = ?`,
				string(raw), w.ReplyByMS, w.Nudge, pending); err != nil {
				return err
			}
			continue
		}
		next := now
		if last != nil {
			next = max(now, *last+DebounceMS)
		}
		raw, _ := json.Marshal(fresh)
		if _, err := tx.Exec(`INSERT INTO webhook_posts(agent, thread, messages, reply_by_ms, nudge, attempts, next_at_ms, created_ms)
			VALUES (?, ?, ?, ?, ?, 0, ?, ?)`, w.Agent, w.Thread, string(raw), w.ReplyByMS, w.Nudge, next, now); err != nil {
			return err
		}
	}
	return nil
}

type pending struct {
	id                 int64
	agent, thread      string
	messages           []string
	replyBy            *int64
	nudge              bool
	attempts           int64
	webhookURL, secret string
}

// dueNow lists the posts due now to hosted agents that are awake and have a webhook.
func dueNow(tx *store.Tx, now int64) ([]pending, error) {
	return store.Rows(tx, func(row store.Scanner) (pending, error) {
		var p pending
		var messages string
		var replyBy sql.NullInt64
		if err := row.Scan(&p.id, &p.agent, &p.thread, &messages, &replyBy, &p.nudge, &p.attempts, &p.webhookURL, &p.secret); err != nil {
			return p, err
		}
		json.Unmarshal([]byte(messages), &p.messages)
		if replyBy.Valid {
			p.replyBy = &replyBy.Int64
		}
		return p, nil
	}, `SELECT p.id, p.agent, p.thread, p.messages, p.reply_by_ms, p.nudge, p.attempts, a.webhook_url, a.webhook_secret
		FROM webhook_posts p JOIN agents a ON a.id = p.agent WHERE p.outcome IS NULL AND p.next_at_ms <= ?
		AND a.webhook_url IS NOT NULL AND a.presence <> ? ORDER BY p.next_at_ms, p.id`, now, registry.Offline)
}

// settle records one attempt: sent wakes the agent; a failure retries after its backoff, and the last one
// fails every pending post of the agent and takes it offline.
func settle(tx *store.Tx, p pending, failed string) error {
	attempt, now := p.attempts+1, platform.NowMS()
	var outcome, done, retryAt any
	switch {
	case failed == "":
		outcome, done = "sent", now
	case attempt > int64(len(BackoffMS)):
		outcome, done = "failed", now
	default:
		retryAt = now + BackoffMS[attempt-1]
	}
	res, err := tx.Exec(`UPDATE webhook_posts SET attempts = ?, outcome = ?, done_ms = ?, next_at_ms = coalesce(?, next_at_ms)
		WHERE id = ? AND outcome IS NULL AND attempts = ?`, attempt, outcome, done, retryAt, p.id, p.attempts)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return nil
	}
	space, err := registry.AgentSpace(tx, p.agent)
	if err != nil {
		return err
	}
	kind := "wake.sent"
	if failed != "" {
		kind = "wake.failed"
	}
	if _, err := events.Append(tx, space, kind, access.Hub, p.thread, map[string]any{"agent": p.agent, "attempt": attempt}); err != nil {
		return err
	}
	platform.Log(kind, "agent", p.agent, "thread", p.thread, "attempt", attempt, "reason", failed)
	signals := []string{"wake"}
	if failed != "" {
		if outcome == nil {
			return nil
		}
		if _, err := tx.Exec(`UPDATE webhook_posts SET outcome = 'failed', done_ms = ? WHERE agent = ? AND outcome IS NULL`,
			now, p.agent); err != nil {
			return err
		}
		signals = []string{"run_end", "webhook_fails_3x"}
	}
	for _, s := range signals {
		if _, err := registry.RecordSignal(tx, p.agent, s); err != nil {
			return err
		}
	}
	return nil
}

// DeliverWakes gathers what hosted agents have waiting and posts each due wake, outside any transaction:
// each agent's posts go in order on their own goroutine, so a webhook that does not answer delays only its
// own agent.
func DeliverWakes(db *store.DB) error {
	var due []pending
	if err := db.Write(func(tx *store.Tx) (err error) {
		if err = gather(tx, platform.NowMS()); err != nil {
			return err
		}
		due, err = dueNow(tx, platform.NowMS())
		return err
	}); err != nil {
		return err
	}
	byAgent := map[string][]pending{}
	var agents []string
	for _, p := range due {
		if byAgent[p.agent] == nil {
			agents = append(agents, p.agent)
		}
		byAgent[p.agent] = append(byAgent[p.agent], p)
	}
	failures := make([]error, len(agents))
	var wg sync.WaitGroup
	for i, agent := range agents {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for _, p := range byAgent[agent] {
				text := instructions
				if p.nudge {
					text = nudgeInstructions
				}
				failed := post(p.webhookURL, p.secret, wakeOf(p.agent, []string{p.thread}, p.messages, p.replyBy, text))
				if err := db.Write(func(tx *store.Tx) error { return settle(tx, p, failed) }); err != nil {
					failures[i] = err
					return
				}
			}
		}()
	}
	wg.Wait()
	return errors.Join(failures...)
}

func register(ctx *hub.Ctx) (any, error) {
	var b struct{ Agent, URL, Secret string }
	ctx.Decode(&b)
	var card map[string]any
	if err := ctx.DB.Read(func(tx *store.Tx) (err error) { card, err = registry.CardOf(tx, b.Agent); return }); err != nil {
		return nil, err
	}
	if card["owner"] != ctx.Caller.Owner {
		return nil, platform.Errorf("forbidden", "Register webhooks only for your own hosted agents.", "%s belongs to %s", b.Agent, card["owner"])
	}
	if card["kind"] != "hosted_agent" {
		return nil, platform.Errorf("invalid_input", "Sessions are reached through their daemon; only hosted agents get a webhook.",
			"$.agent: %s is a %s, not a hosted agent", b.Agent, card["kind"])
	}
	if _, err := resolve(b.URL); err != nil {
		return nil, err
	}
	if failed := post(b.URL, b.Secret, wakeOf(b.Agent, nil, nil, nil, pingInstructions)); failed != "" {
		return nil, platform.Errorf("invalid_input", "Make the webhook answer a signed POST with 2xx, then register it again.",
			"$.url: the signed test ping failed: %s", failed)
	}
	var state string
	if err := ctx.DB.Write(func(tx *store.Tx) (err error) { state, err = registry.SetWebhook(tx, b.Agent, b.URL, b.Secret); return }); err != nil {
		return nil, err
	}
	platform.Log("webhook.registered", "agent", b.Agent, "presence", state)
	return map[string]any{"ok": true}, nil
}

func Register(h *hub.Hub) {
	h.Add("webhooks", hub.Route{Method: "POST", Path: "/v1/webhook", Roles: []string{"owner"},
		Scope: registry.ByAgent(hub.Field("agent")), Schema: "webhook@1", Handle: register})
	h.AddTick(hub.Tick{Name: "webhooks.deliver_wakes", Run: DeliverWakes})
}
