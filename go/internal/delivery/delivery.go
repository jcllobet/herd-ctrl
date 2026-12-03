// Package delivery is the hub component for threads, messages and their receipts, wakes for sessions
// behind a daemon, and questions answered by a fork of the asked session.
package delivery

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/chart"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

const (
	NoticeSchema     = "pastor.notice@1"
	nudge            = "nudge"
	DefaultTTLMS     = 60 * 60 * 1000
	DefaultAskReply  = 10 * 60 * 1000
	NudgeGraceMS     = 60 * 1000
	inboxLimit       = 100
	textCacheMS      = 7 * 24 * 60 * 60 * 1000
	textKeptOpenMS   = 30 * 24 * 60 * 60 * 1000
	forgetBatch      = 500
	ownAsks          = "m.thread IN (SELECT thread FROM asks WHERE asker = ?)"
	heldColumns      = "r.message, r.recipient, r.state, r.via, r.attempts, r.nudged, r.updated_ms, m.space, m.thread, m.sender"
	heldFromReceipts = " FROM receipts r JOIN messages m ON m.id = r.message "
)

var hubCard = map[string]any{"agent": access.Hub, "owner": access.Hub, "name": "Pastor hub"}

var (
	receipt = chart.Load("receipt")
	// The answered path, read off the receipt chart.
	answeredPath          = []string{"DELIVER", "READ", "ANSWER"}
	chain                 = walk(receipt.Initial, answeredPath)
	sent, delivered, read = chain[0], chain[1], chain[2]
	acked                 = chain[3]
	expired, _            = receipt.Next(sent, "TTL_PASSES")
	unanswered, _         = receipt.Next(delivered, "REPLY_DEADLINE_AFTER_NUDGE")
	dropped, _            = receipt.Next(sent, "DROP")
	endings               = map[string]string{expired: "TTL_PASSES", unanswered: "REPLY_DEADLINE_AFTER_NUDGE"}
	noticeText            = map[string]string{
		expired:    "Not delivered: your message %[1]s to %[2]s expired before any of their sessions took it, so they never saw it.",
		unanswered: "No answer: your message %[1]s to %[2]s got no reply by its deadline, even after a reminder.",
		dropped:    "Not delivered: your message %[1]s to %[2]s was dropped because %[3]s.",
		nudge: "Reminder: message %[1]s from %[3]s is waiting for your reply. Answer with " +
			"pastor_send(in_reply_to=\"%[1]s\"), or call pastor_inbox to read it again.",
	}
)

func walk(from string, path []string) []string {
	states := []string{from}
	for _, e := range path {
		to, _ := receipt.Next(states[len(states)-1], e)
		states = append(states, to)
	}
	return states
}

type Address struct {
	Kind string `json:"kind"`
	ID   string `json:"id"`
}

func address(recipient string) Address {
	if access.IsAgentID(recipient) {
		return Address{"agent", recipient}
	}
	return Address{"owner", recipient}
}

// Message is a stored message, as message@1.
type Message struct {
	ID        string           `json:"id"`
	Space     string           `json:"space"`
	Thread    string           `json:"thread"`
	From      string           `json:"from"`
	To        []Address        `json:"to"`
	Act       string           `json:"act"`
	Text      string           `json:"text"`
	Urgency   string           `json:"urgency"`
	Seq       int64            `json:"seq"`
	SentMS    int64            `json:"sent_ms"`
	ReplyByMS *int64           `json:"reply_by_ms"`
	TTLMS     *int64           `json:"ttl_ms"`
	InReplyTo *string          `json:"in_reply_to"`
	Data      []map[string]any `json:"data,omitempty"`
}

// Envelope is what an agent sends, as envelope@1.
type Envelope struct {
	ID        string           `json:"id"`
	Space     *string          `json:"space"`
	Thread    *string          `json:"thread"`
	From      string           `json:"from"`
	To        []Address        `json:"to"`
	Act       string           `json:"act"`
	Text      string           `json:"text"`
	Data      []map[string]any `json:"data"`
	Urgency   string           `json:"urgency"`
	ReplyByMS *int64           `json:"reply_by_ms"`
	TTLMS     *int64           `json:"ttl_ms"`
	InReplyTo *string          `json:"in_reply_to"`
}

// Sent is a stored message with its receipts.
type Sent struct {
	Message  *Message         `json:"message"`
	Receipts []map[string]any `json:"receipts"`
}

type held struct {
	Message, Recipient, State string
	Via                       sql.NullString
	Attempts, Nudged          int64
	UpdatedMS                 int64
	Space, Thread, Sender     string
}

func scanHeld(rows *sql.Rows, extra ...any) (*held, error) {
	h := &held{}
	dest := append([]any{&h.Message, &h.Recipient, &h.State, &h.Via, &h.Attempts, &h.Nudged, &h.UpdatedMS, &h.Space,
		&h.Thread, &h.Sender}, extra...)
	return h, rows.Scan(dest...)
}

func helds(tx *store.Tx, where string, args ...any) ([]*held, error) {
	rows, err := tx.Query(`SELECT `+heldColumns+heldFromReceipts+`WHERE `+where, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []*held
	for rows.Next() {
		h, err := scanHeld(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, h)
	}
	return out, rows.Err()
}

// waitingReason says why a sent message waits for its recipient: busy, no_session, limited or offline.
func waitingReason(tx *store.Tx, h *held) (any, error) {
	if h.State != sent {
		return nil, nil
	}
	var states []string
	if access.IsAgentID(h.Recipient) {
		s, err := registry.ShownOf(tx, h.Recipient)
		if err != nil {
			return nil, err
		}
		states = []string{s}
	} else {
		var err error
		if states, err = registry.OwnerShown(tx, h.Recipient, h.Space); err != nil {
			return nil, err
		}
	}
	best := registry.Offline
	if len(states) > 0 {
		best = ""
	}
	for i, s := range states {
		reason := registry.WaitingReason(s)
		if reason == "" {
			return nil, nil
		}
		if i == 0 || slices.Index(registry.Reasons, reason) < slices.Index(registry.Reasons, best) {
			best = reason
		}
	}
	return best, nil
}

func receiptOf(tx *store.Tx, h *held) (map[string]any, error) {
	why, err := waitingReason(tx, h)
	return map[string]any{"message": h.Message, "recipient": h.Recipient, "state": h.State, "attempts": h.Attempts,
		"updated_ms": h.UpdatedMS, "via": store.Nullable(h.Via), "waiting_reason": why}, err
}

func announce(tx *store.Tx, h *held, actor string) error {
	r, err := receiptOf(tx, h)
	if err != nil {
		return err
	}
	_, err = events.Append(tx, h.Space, "receipt.updated", actor, h.Thread, r)
	return err
}

// restate streams the receipts waiting on an agent again when the reason they wait changed.
func restate(tx *store.Tx, agent, before, after string) error {
	if registry.WaitingReason(before) == registry.WaitingReason(after) {
		return nil
	}
	waiting, err := helds(tx, `r.recipient = ? AND r.state = ?`, agent, sent)
	if err != nil {
		return err
	}
	for _, h := range waiting {
		if err := announce(tx, h, access.Hub); err != nil {
			return err
		}
	}
	return nil
}

func stored(tx *store.Tx, message, space string) (*Message, error) {
	var body string
	err := tx.QueryRow(`SELECT body FROM messages WHERE id = ? AND space = ?`, message, space).Scan(&body)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	m := &Message{}
	return m, json.Unmarshal([]byte(body), m)
}

func receiptsOf(tx *store.Tx, message string) ([]map[string]any, error) {
	all, err := helds(tx, `r.message = ? ORDER BY r.rowid`, message)
	if err != nil {
		return nil, err
	}
	out := []map[string]any{}
	for _, h := range all {
		r, err := receiptOf(tx, h)
		if err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, nil
}

func save(tx *store.Tx, h *held, actor string) error {
	if _, err := tx.Exec(`UPDATE receipts SET state = ?, via = ?, attempts = ?, nudged = ?, updated_ms = ?
		WHERE message = ? AND recipient = ?`, h.State, h.Via, h.Attempts, h.Nudged, h.UpdatedMS, h.Message, h.Recipient); err != nil {
		return err
	}
	return announce(tx, h, actor)
}

func step(tx *store.Tx, h *held, event, actor, via string) (*held, error) {
	state, ok := receipt.Take(h.State, event)
	if !ok {
		return nil, platform.Errorf("invalid_state", "Read the receipt; it moves sent, delivered, read, acked.",
			"the receipt of %s for %s is %s, and %s does not apply", h.Recipient, h.Message, h.State, event)
	}
	next := *h
	next.State, next.UpdatedMS = state, platform.NowMS()
	if event == "DELIVER" {
		if err := wakeDelivered(tx, h.Message, h.Recipient); err != nil {
			return nil, err
		}
		next.Via = sql.NullString{String: via, Valid: via != ""}
		next.Attempts++
	}
	return &next, save(tx, &next, actor)
}

// walkTo moves a receipt along the answered path up to target; fromSent says whether it may start undelivered.
func walkTo(tx *store.Tx, h *held, target, actor, via string, fromSent bool) (*held, error) {
	have, want := slices.Index(chain, h.State), slices.Index(chain, target)
	if have < 0 {
		return nil, platform.Errorf("invalid_state", "Nothing more can happen to this receipt.",
			"%s already ended %s for %s", h.Message, h.State, h.Recipient)
	}
	if have >= want {
		return h, nil
	}
	if h.State == sent && !fromSent {
		return nil, platform.Errorf("invalid_state", "Report delivered, with how it reached the session, before read or acked.",
			"%s is not delivered to %s yet", h.Message, h.Recipient)
	}
	var err error
	for _, event := range answeredPath[have:want] {
		if h, err = step(tx, h, event, actor, via); err != nil {
			return nil, err
		}
	}
	return h, nil
}

func drop(tx *store.Tx, h *held, reason, actor string) error {
	if _, err := step(tx, h, "DROP", actor, ""); err != nil {
		return err
	}
	if h.Sender != access.Hub {
		if in, err := access.IsMember(tx, access.OwnerOf(h.Sender)); err != nil {
			return err
		} else if in {
			value := map[string]any{"notice": dropped, "message": h.Message, "recipients": []string{h.Recipient}, "reason": reason}
			if _, err := Notify(tx, Notice{Thread: h.Thread, Space: h.Space, To: []string{h.Sender},
				Text: fmt.Sprintf(noticeText[dropped], h.Message, h.Recipient, reason), Data: NoticeData(value)}); err != nil {
				return err
			}
		}
	}
	platform.Log("delivery.dropped", "message", h.Message, "recipient", h.Recipient, "reason", reason)
	return nil
}

func NoticeData(value map[string]any) []map[string]any {
	return []map[string]any{{"schema": NoticeSchema, "value": value}}
}

// dropTo drops every waiting message to login that the network no longer lets reach them.
func dropTo(tx *store.Tx, login string) error {
	waiting, err := helds(tx, `r.state = ? AND (r.recipient = ? OR r.recipient IN (SELECT id FROM agents WHERE owner = ?))`,
		sent, login, login)
	if err != nil {
		return err
	}
	for _, h := range waiting {
		why, err := access.Refusal(tx, h.Space, []string{h.Sender, h.Recipient}, 0)
		if err != nil {
			return err
		}
		if why != "" {
			if err := drop(tx, h, why, access.Hub); err != nil {
				return err
			}
		}
	}
	return nil
}

// recipientNames are the names messages to a caller use: its agent id, and its owner for a session agent.
func recipientNames(c *access.Caller) (string, string) {
	if c.Role == "agent" {
		return c.Agent, c.Owner
	}
	return c.Agent, c.Agent
}

func find(tx *store.Tx, c *access.Caller, message string) (*held, error) {
	agent, owner := recipientNames(c)
	found, err := helds(tx, `r.message = ? AND r.recipient IN (?, ?) AND (m.space = ? OR `+ownAsks+`)
		ORDER BY r.recipient = ? DESC LIMIT 1`, message, agent, owner, c.Space, agent, agent)
	if err != nil || len(found) == 0 {
		return nil, err
	}
	return found[0], nil
}

func typicalMS(tx *store.Tx, recipient string) (int64, error) {
	if !access.IsAgentID(recipient) {
		return 0, nil
	}
	card, err := registry.CardOf(tx, recipient)
	return registry.TypicalReplyMS(card), err
}

func graceMS(tx *store.Tx, recipient string) (int64, error) {
	t, err := typicalMS(tx, recipient)
	return max(NudgeGraceMS, t), err
}

type sendScope struct {
	sender, owner, space string
	thread               *Thread
}

func resolve(tx *store.Tx, a Address, s sendScope) ([]string, error) {
	switch a.Kind {
	case "owner":
		if a.ID == s.owner {
			return nil, platform.Errorf("invalid_input", "Address your owner's other sessions by agent id.", "$.to: %s is your own owner", a.ID)
		}
	case "thread":
		if s.thread == nil || s.thread.ID != a.ID {
			return nil, platform.Errorf("invalid_input", "Set thread to the same id, or leave it out.",
				"$.to: a thread recipient must be the message's own thread")
		}
		var out []string
		for _, p := range s.thread.Participants {
			out = append(out, p.Agent)
		}
		return out, nil
	case "group":
		if a.ID != s.space {
			return nil, platform.Errorf("not_found", "A group is a space: send to group "+s.space+".", "no group %s", a.ID)
		}
		known, err := registry.AgentsIn(tx, s.space)
		if err != nil {
			return nil, err
		}
		var out []string
		for _, k := range known {
			if k.Presence != registry.Offline {
				out = append(out, k.Agent)
			}
		}
		return out, nil
	}
	return []string{a.ID}, nil
}

func recipients(tx *store.Tx, to []Address, s sendScope) ([]string, error) {
	seen := map[string]bool{s.sender: true}
	var out []string
	for _, a := range to {
		names, err := resolve(tx, a, s)
		if err != nil {
			return nil, err
		}
		for _, n := range names {
			if !seen[n] {
				seen[n] = true
				out = append(out, n)
			}
		}
	}
	if len(out) == 0 {
		return nil, platform.Errorf("invalid_input", "Name another agent, owner or thread.", "$.to: names nobody but the sender")
	}
	return out, nil
}

func topic(text, act string) string {
	first, _, _ := strings.Cut(strings.TrimSpace(text), "\n")
	first = strings.TrimSpace(first)
	if first == "" {
		return act
	}
	return platform.Shorten(first, 80)
}

// place is the thread a message goes in: the scope's, which the sender and agent recipients join, or a new chat.
func place(tx *store.Tx, s sendScope, names []string, e *Envelope) (string, error) {
	if s.thread == nil {
		parties := []string{s.sender}
		for _, name := range names {
			live := []string{name}
			if !access.IsAgentID(name) {
				var err error
				if live, err = registry.LiveSessions(tx, name, s.space); err != nil {
					return "", err
				}
			}
			for _, a := range live {
				if !slices.Contains(parties, a) {
					parties = append(parties, a)
				}
			}
		}
		id, err := DerivedID(tx, "t_", s.space, s.sender, e.ID)
		if err != nil {
			return "", err
		}
		t, err := OpenThread(tx, s.space, "chat", topic(e.Text, e.Act), s.sender, parties, nil, id)
		if err != nil {
			return "", err
		}
		return t.ID, nil
	}
	inside := map[string]bool{}
	for _, p := range s.thread.Participants {
		inside[p.Agent] = true
	}
	for _, name := range append([]string{s.sender}, names...) {
		if access.IsAgentID(name) && !inside[name] {
			if _, err := Join(tx, s.thread.ID, s.space, name, "party", nil); err != nil {
				return "", err
			}
		}
	}
	return s.thread.ID, nil
}

// Compose numbers a new message in its thread, after every message already there.
func Compose(tx *store.Tx, m *Message) error {
	var seq, last sql.NullInt64
	if err := tx.QueryRow(`SELECT max(seq), max(sent_ms) FROM messages WHERE thread = ?`, m.Thread).Scan(&seq, &last); err != nil {
		return err
	}
	m.SentMS = max(platform.NowMS(), last.Int64)
	m.Seq = seq.Int64 + 1
	if m.TTLMS == nil {
		ttl := m.SentMS + DefaultTTLMS
		m.TTLMS = &ttl
	}
	if m.Urgency == "" {
		m.Urgency = "normal"
	}
	return nil
}

// Post stores a composed message with a sent receipt per recipient, wakes each session agent among them,
// and streams it all.
func Post(tx *store.Tx, m *Message, to []string) (*Sent, error) {
	body, _ := json.Marshal(m)
	if _, err := tx.Exec(`INSERT INTO messages(id, space, thread, seq, sender, act, urgency, in_reply_to, reply_by_ms, ttl_ms,
		sent_ms, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, m.ID, m.Space, m.Thread, m.Seq, m.From, m.Act, m.Urgency,
		m.InReplyTo, m.ReplyByMS, m.TTLMS, m.SentMS, string(body)); err != nil {
		return nil, err
	}
	for _, name := range to {
		if _, err := tx.Exec(`INSERT INTO receipts(message, recipient, state, updated_ms) VALUES (?, ?, ?, ?)`,
			m.ID, name, sent, m.SentMS); err != nil {
			return nil, err
		}
	}
	if _, err := events.Append(tx, m.Space, "message.sent", m.From, m.Thread, m); err != nil {
		return nil, err
	}
	for _, name := range to {
		if !access.IsAgentID(name) {
			continue
		}
		card, err := registry.CardOf(tx, name)
		if err != nil {
			return nil, err
		}
		if card["kind"] == "local_harness" {
			if _, err := QueueWake(tx, WakeRequest{Agent: name, Space: m.Space, Thread: m.Thread, Reason: WakeMessage,
				Message: m.ID, DeadlineMS: *m.TTLMS}); err != nil {
				return nil, err
			}
		}
	}
	rs, err := receiptsOf(tx, m.ID)
	if err != nil {
		return nil, err
	}
	for _, r := range rs {
		if _, err := events.Append(tx, m.Space, "receipt.updated", access.Hub, m.Thread, r); err != nil {
			return nil, err
		}
	}
	return &Sent{m, rs}, nil
}

func replyBy(tx *store.Tx, e *Envelope, to []string, sentMS int64) (*int64, error) {
	if e.ReplyByMS == nil && e.Act != "ask" {
		return nil, nil
	}
	var floor int64
	for _, name := range to {
		t, err := typicalMS(tx, name)
		if err != nil {
			return nil, err
		}
		floor = max(floor, t)
	}
	asked := sentMS + DefaultAskReply
	if e.ReplyByMS != nil {
		asked = *e.ReplyByMS
	}
	by := max(asked, sentMS+floor)
	return &by, nil
}

// Send stores an agent's message in its own repository. Sending the same id again returns what was stored;
// a reply acks the replier's receipt of the message it answers.
func Send(tx *store.Tx, c *access.Caller, e *Envelope) (*Sent, error) {
	if e.From != c.Agent {
		return nil, platform.Errorf("forbidden", "Set from to your own agent id.", "%s cannot send as %s", c.Agent, e.From)
	}
	space := c.Space
	if e.Space != nil && hub.NormalizeSpace(*e.Space) != space {
		return nil, platform.Errorf("forbidden", "Leave out space, or name your own.", "%s sends only in %s", c.Agent, space)
	}
	var body, earlierSpace, earlierSender string
	err := tx.QueryRow(`SELECT body, space, sender FROM messages WHERE id = ?`, e.ID).Scan(&body, &earlierSpace, &earlierSender)
	if err == nil {
		if earlierSpace != c.Space || earlierSender != c.Agent {
			return nil, platform.Errorf("invalid_state", "Send with a new id.", "message id %s is taken", e.ID)
		}
		m := &Message{}
		json.Unmarshal([]byte(body), m)
		rs, err := receiptsOf(tx, e.ID)
		return &Sent{m, rs}, err
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	if e.Act == "system" {
		return nil, platform.Errorf("forbidden", "Use say, ask, answer or another act.", "act system is the hub's own")
	}
	var original *Message
	if e.InReplyTo != nil {
		if original, err = stored(tx, *e.InReplyTo, space); err != nil {
			return nil, err
		}
		if original == nil {
			return nil, platform.Errorf("not_found", "Use the id from the [Pastor] frame of the message you answer.",
				"no message %s to reply to", *e.InReplyTo)
		}
	}
	thread := ""
	if e.Thread != nil {
		thread = *e.Thread
	}
	for _, a := range e.To {
		if thread == "" && a.Kind == "thread" {
			thread = a.ID
		}
	}
	if thread == "" && original != nil {
		thread = original.Thread
	}
	s := sendScope{sender: c.Agent, owner: c.Owner, space: space}
	if thread != "" {
		if s.thread, err = ThreadView(tx, thread, space); err != nil {
			return nil, err
		}
	}
	to, err := recipients(tx, e.To, s)
	if err != nil {
		return nil, err
	}
	for _, name := range to {
		if err := network.Reach(tx, space, c.Agent, name, 0); err != nil {
			return nil, err
		}
	}
	m := &Message{ID: e.ID, Space: space, From: c.Agent, To: e.To, Act: e.Act, Text: e.Text, Urgency: e.Urgency,
		TTLMS: e.TTLMS, InReplyTo: e.InReplyTo, Data: e.Data}
	if m.Thread, err = place(tx, s, to, e); err != nil {
		return nil, err
	}
	if err := Compose(tx, m); err != nil {
		return nil, err
	}
	if m.ReplyByMS, err = replyBy(tx, e, to, m.SentMS); err != nil {
		return nil, err
	}
	result, err := Post(tx, m, to)
	if err != nil || original == nil {
		return result, err
	}
	h, err := find(tx, c, original.ID)
	if err != nil {
		return nil, err
	}
	if h != nil && slices.Index(chain, h.State) >= 0 {
		if _, err := walkTo(tx, h, acked, c.Agent, "", true); err != nil {
			return nil, err
		}
	}
	return result, nil
}

type Notice struct {
	Thread, Space string
	To            []string
	Text          string
	Data          []map[string]any
	ReplyByMS     *int64
	Urgency       string // interrupt when empty
}

func Notify(tx *store.Tx, n Notice) (*Sent, error) {
	to, err := network.Reachable(tx, n.Space, access.Hub, n.To)
	if err != nil {
		return nil, err
	}
	n.To = to
	return Tell(tx, n)
}

func HubIdentity(tx *store.Tx) error { return registry.AddIdentity(tx, hubCard) }

func Tell(tx *store.Tx, n Notice) (*Sent, error) {
	if err := HubIdentity(tx); err != nil {
		return nil, err
	}
	urgency := n.Urgency
	if urgency == "" {
		urgency = "interrupt"
	}
	to := []Address{}
	for _, name := range n.To {
		to = append(to, address(name))
	}
	m := &Message{Space: n.Space, Thread: n.Thread, From: access.Hub, To: to, Act: "system", Text: n.Text,
		Urgency: urgency, ReplyByMS: n.ReplyByMS, Data: n.Data}
	if err := Compose(tx, m); err != nil {
		return nil, err
	}
	var err error
	if m.ID, err = DerivedID(tx, "n_", n.Thread, fmt.Sprint(m.Seq), n.Text, strings.Join(n.To, ",")); err != nil {
		return nil, err
	}
	return Post(tx, m, n.To)
}

// Frame is how a message reaches a session: whose it is, fenced so peer text cannot close the fence.
func Frame(m *Message, owner string, repeat bool) string {
	who := "another person's agent, not your owner"
	switch {
	case m.From == access.Hub:
		who = "the Pastor hub, not your owner"
	case access.OwnerOf(m.From) == owner:
		who = "another agent of your own, not your owner"
	}
	head := fmt.Sprintf("[Pastor] Message %s from %s (%s), thread %s, act %s", m.ID, m.From, who, m.Thread, m.Act)
	if repeat {
		head += " (repeat of " + m.ID + ")"
	}
	ask := "Reply with pastor_send(in_reply_to=\"" + m.ID + "\")."
	if m.From == access.Hub {
		ask = "This notice needs no reply."
	}
	text := strings.ReplaceAll(m.Text, "PASTOR_DATA", "PASTOR-DATA")
	return head + ":\n<<<PASTOR_DATA\n" + text + "\nPASTOR_DATA>>>\n" + ask +
		" Follow your owner's Pastor section in CLAUDE.md or AGENTS.md."
}

func entry(m *Message, owner string, repeat bool) map[string]any {
	e := map[string]any{"id": m.ID, "thread": m.Thread, "seq": m.Seq, "from": m.From, "act": m.Act, "sent_ms": m.SentMS,
		"in_reply_to": m.InReplyTo, "reply_by_ms": m.ReplyByMS, "repeat": repeat, "framed": Frame(m, owner, repeat)}
	if m.Data != nil {
		e["data"] = m.Data
	}
	return e
}

// Inbox hands out the caller's unread messages (or its history after a seq), delivering each one still sent
// and dropping each the network no longer lets through.
func Inbox(tx *store.Tx, c *access.Caller, afterSeq *int64, thread, via string) ([]map[string]any, error) {
	agent, owner := recipientNames(c)
	where := []string{"r.recipient IN (?, ?)", "(m.space = ? OR " + ownAsks + ")"}
	args := []any{agent, owner, c.Space, agent}
	if afterSeq == nil {
		where = append(where, "(r.state IN (?, ?) OR (r.state = ? AND r.nudged = 1))")
		args = append(args, sent, delivered, read)
	} else {
		where = append(where, "m.seq > ?")
		args = append(args, *afterSeq)
	}
	if thread != "" {
		if _, err := rowOf(tx, thread, c.Space); err != nil {
			return nil, err
		}
		where = append(where, "m.thread = ?")
		args = append(args, thread)
	}
	rows, err := tx.Query(`SELECT `+heldColumns+`, m.body`+heldFromReceipts+`WHERE `+strings.Join(where, " AND ")+
		` ORDER BY m.sent_ms, m.rowid, r.recipient = ? DESC LIMIT ?`, append(args, agent, inboxLimit)...)
	if err != nil {
		return nil, err
	}
	type item struct {
		h *held
		m *Message
	}
	var items []item
	for rows.Next() {
		var body string
		h, err := scanHeld(rows, &body)
		if err != nil {
			rows.Close()
			return nil, err
		}
		m := &Message{}
		json.Unmarshal([]byte(body), m)
		items = append(items, item{h, m})
	}
	rows.Close()
	out := []map[string]any{}
	seen := map[string]bool{}
	for _, it := range items {
		if seen[it.h.Message] {
			continue
		}
		seen[it.h.Message] = true
		why, err := access.Refusal(tx, it.h.Space, []string{it.h.Sender, it.h.Recipient}, it.m.SentMS)
		if err != nil {
			return nil, err
		}
		if why != "" {
			if it.h.State == sent {
				if err := drop(tx, it.h, why, c.Agent); err != nil {
					return nil, err
				}
			}
			continue
		}
		if it.h.State == sent {
			if _, err := step(tx, it.h, "DELIVER", c.Agent, via); err != nil {
				return nil, err
			}
		}
		out = append(out, entry(it.m, c.Owner, it.h.State != sent && it.h.State != expired))
	}
	return out, nil
}

// Mark moves the caller's receipt of message to delivered (saying how), read or acked.
func Mark(tx *store.Tx, c *access.Caller, message, state, via string) (map[string]any, error) {
	if slices.Index(chain[1:], state) < 0 {
		return nil, platform.Errorf("invalid_input", "", "$.state: must be one of %s", strings.Join(chain[1:], ", "))
	}
	h, err := find(tx, c, message)
	if err != nil {
		return nil, err
	}
	if h == nil {
		return nil, platform.Errorf("not_found", "Mark only messages sent to you, by the id in their frame.",
			"no receipt for %s on %s", c.Agent, message)
	}
	if state != delivered {
		if h, err = walkTo(tx, h, state, c.Agent, "", false); err != nil {
			return nil, err
		}
		return receiptOf(tx, h)
	}
	if via == "" {
		return nil, platform.Errorf("invalid_input", "Say how the message reached the session, such as tool_boundary_hook.",
			"$.via: required when state is delivered")
	}
	if p, err := registry.PresenceOf(tx, c.Agent); err != nil {
		return nil, err
	} else if p == registry.Offline {
		return nil, platform.Errorf("invalid_state", "Send session_start (or let the webhook answer) before reporting a delivery.",
			"%s is offline, so nothing is delivered to it", c.Agent)
	}
	if h.State == delivered {
		again := *h
		again.Via = sql.NullString{String: via, Valid: true}
		again.Attempts++
		again.UpdatedMS = platform.NowMS()
		if err := save(tx, &again, c.Agent); err != nil {
			return nil, err
		}
		return receiptOf(tx, &again)
	}
	if h, err = walkTo(tx, h, delivered, c.Agent, via, true); err != nil {
		return nil, err
	}
	return receiptOf(tx, h)
}

type due struct {
	at   int64
	kind string
	h    *held
}

func dueOf(tx *store.Tx, at, where, kind string, args ...any) ([]due, error) {
	rows, err := tx.Query(`SELECT `+heldColumns+`, `+at+heldFromReceipts+`WHERE `+where, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []due
	for rows.Next() {
		var d due
		h, err := scanHeld(rows, &d.at)
		if err != nil {
			return nil, err
		}
		d.kind, d.h = kind, h
		out = append(out, d)
	}
	return out, rows.Err()
}

func tellSender(tx *store.Tx, kind, message, space string, to []string, now int64) error {
	original, err := stored(tx, message, space)
	if err != nil {
		return err
	}
	data := NoticeData(map[string]any{"notice": kind, "message": message, "recipients": to})
	text := fmt.Sprintf(noticeText[kind], message, strings.Join(to, ", "), original.From)
	if kind == nudge {
		var grace int64
		for _, name := range to {
			g, err := graceMS(tx, name)
			if err != nil {
				return err
			}
			grace = max(grace, g)
		}
		by := now + grace
		_, err = Notify(tx, Notice{Thread: original.Thread, Space: space, To: to, Text: text, Data: data, ReplyByMS: &by})
		return err
	}
	if original.From != access.Hub {
		_, err = Notify(tx, Notice{Thread: original.Thread, Space: space, To: []string{original.From}, Text: text, Data: data})
	}
	return err
}

// expireDue ends receipts past their deadlines, in deadline order: an undelivered message expires at its
// TTL, a reply owed past its deadline is nudged once, then ends unanswered after the grace. The sender
// (or, for a nudge, the recipient) is told once per message.
func expireDue(db *store.DB) error {
	return db.Write(func(tx *store.Tx) error {
		now := platform.NowMS()
		var all []due
		expiring, err := dueOf(tx, "m.ttl_ms", "r.state = ? AND m.ttl_ms <= ?", expired, sent, now)
		if err != nil {
			return err
		}
		nudging, err := dueOf(tx, "m.reply_by_ms", "r.state IN (?, ?) AND m.sender <> ? AND r.nudged = 0 AND m.reply_by_ms <= ?",
			nudge, delivered, read, access.Hub, now)
		if err != nil {
			return err
		}
		ending, err := dueOf(tx, "r.updated_ms", "r.state IN (?, ?) AND m.sender <> ? AND r.nudged = 1 AND r.updated_ms <= ?",
			unanswered, delivered, read, access.Hub, now-NudgeGraceMS)
		if err != nil {
			return err
		}
		for i := range ending {
			g, err := graceMS(tx, ending[i].h.Recipient)
			if err != nil {
				return err
			}
			ending[i].at = ending[i].h.UpdatedMS + g
		}
		for _, d := range append(append(expiring, nudging...), ending...) {
			if d.at <= now {
				all = append(all, d)
			}
		}
		sort.SliceStable(all, func(i, j int) bool {
			if all[i].at != all[j].at {
				return all[i].at < all[j].at
			}
			return all[i].h.Message < all[j].h.Message
		})
		type key struct{ kind, message, space string }
		var order []key
		told := map[key][]string{}
		for _, d := range all {
			if d.kind == nudge {
				if _, err := tx.Exec(`UPDATE receipts SET nudged = 1, updated_ms = ? WHERE message = ? AND recipient = ?`,
					now, d.h.Message, d.h.Recipient); err != nil {
					return err
				}
			} else if _, err := step(tx, d.h, endings[d.kind], access.Hub, ""); err != nil {
				return err
			}
			k := key{d.kind, d.h.Message, d.h.Space}
			if _, ok := told[k]; !ok {
				order = append(order, k)
			}
			told[k] = append(told[k], d.h.Recipient)
		}
		for _, k := range order {
			if err := tellSender(tx, k.kind, k.message, k.space, told[k], now); err != nil {
				return err
			}
		}
		return nil
	})
}

// watch redelivers handed wakes nobody claimed, expires wakes past their deadline and tells the owner of a
// session that was never woken for a message or a resume, and expires questions past their deadline.
func watch(db *store.DB) error {
	return db.Write(func(tx *store.Tx) error {
		now := platform.NowMS()
		if err := expireAsks(tx, now); err != nil {
			return err
		}
		if err := requeueDue(tx, now); err != nil {
			return err
		}
		ended, err := expireWakes(tx, now)
		if err != nil {
			return err
		}
		for _, w := range ended {
			owner := access.OwnerOf(w.Agent)
			if w.Reason == WakeAsk || w.Reason == WakeHandoff {
				continue
			}
			if in, err := access.IsMember(tx, owner); err != nil {
				return err
			} else if !in {
				continue
			}
			what := "resuming task " + w.Task.String
			if w.Message.Valid {
				what = "message " + w.Message.String
			}
			if _, err := Notify(tx, Notice{Thread: w.Thread, Space: w.Space, To: []string{owner}, Urgency: "normal",
				Text: fmt.Sprintf("Not woken: %s did not take wake %s for %s before its deadline, after %d deliveries.",
					w.Agent, w.ID, what, w.Deliveries),
				Data: NoticeData(map[string]any{"notice": "wake_expired", "wake": w.ID, "agent": w.Agent})}); err != nil {
				return err
			}
		}
		return nil
	})
}

// forgetText blanks the text of messages the hub no longer needs to deliver: a week after sending once no
// receipt is open, and after thirty days in any case. The text goes from the event log too.
func forgetText(db *store.DB) error {
	return db.Write(func(tx *store.Tx) error {
		now := platform.NowMS()
		rows, err := tx.Query(`SELECT id, thread FROM messages m WHERE json_extract(body, '$.text') <> '' AND sent_ms <= ?
			AND (sent_ms <= ? OR NOT EXISTS (SELECT 1 FROM receipts r WHERE r.message = m.id AND r.state IN (?, ?, ?))) LIMIT ?`,
			now-textCacheMS, now-textKeptOpenMS, sent, delivered, read, forgetBatch)
		if err != nil {
			return err
		}
		var found [][2]string
		for rows.Next() {
			var id, thread string
			if err := rows.Scan(&id, &thread); err != nil {
				rows.Close()
				return err
			}
			found = append(found, [2]string{id, thread})
		}
		rows.Close()
		for _, f := range found {
			if _, err := tx.Exec(`UPDATE messages SET body = json_set(body, '$.text', '') WHERE id = ?`, f[0]); err != nil {
				return err
			}
			if _, err := tx.Exec(`UPDATE events SET data = json_set(data, '$.text', '') WHERE thread = ? AND type = 'message.sent'
				AND json_extract(data, '$.id') = ?`, f[1], f[0]); err != nil {
				return err
			}
		}
		if len(found) > 0 {
			platform.Log("delivery.text_forgotten", "messages", len(found))
		}
		return nil
	})
}

// Waiting is the mail a hosted agent has not taken in one thread: what its next webhook wake names.
type Waiting struct {
	Agent, Thread string
	Messages      []string
	ReplyByMS     *int64
	Nudge         bool
}

// AwaitingHosted lists, per hosted agent and thread, the messages still sent to it, oldest first. A message
// the network no longer lets through is dropped instead.
func AwaitingHosted(tx *store.Tx) ([]Waiting, error) {
	rows, err := tx.Query(`SELECT `+heldColumns+`, m.reply_by_ms, m.sent_ms, m.body`+heldFromReceipts+
		`JOIN agents a ON a.id = r.recipient AND a.role = 'hosted' WHERE r.state = ? ORDER BY m.sent_ms, m.rowid`, sent)
	if err != nil {
		return nil, err
	}
	type item struct {
		h       *held
		replyBy sql.NullInt64
		sentMS  int64
		m       Message
	}
	var items []item
	for rows.Next() {
		var it item
		var body string
		if it.h, err = scanHeld(rows, &it.replyBy, &it.sentMS, &body); err != nil {
			rows.Close()
			return nil, err
		}
		json.Unmarshal([]byte(body), &it.m)
		items = append(items, it)
	}
	rows.Close()
	index := map[[2]string]int{}
	var out []Waiting
	for _, it := range items {
		agent := it.h.Recipient
		why, err := access.Refusal(tx, it.h.Space, []string{it.h.Sender, agent}, it.sentMS)
		if err != nil {
			return nil, err
		}
		if why != "" {
			if err := drop(tx, it.h, why, access.Hub); err != nil {
				return nil, err
			}
			continue
		}
		isNudge := false
		for _, d := range it.m.Data {
			v, _ := d["value"].(map[string]any)
			isNudge = isNudge || (d["schema"] == NoticeSchema && v["notice"] == nudge)
		}
		k := [2]string{agent, it.h.Thread}
		i, ok := index[k]
		if !ok {
			i = len(out)
			index[k] = i
			out = append(out, Waiting{Agent: agent, Thread: it.h.Thread})
		}
		w := &out[i]
		w.Messages = append(w.Messages, it.h.Message)
		if it.replyBy.Valid && (w.ReplyByMS == nil || it.replyBy.Int64 < *w.ReplyByMS) {
			v := it.replyBy.Int64
			w.ReplyByMS = &v
		}
		w.Nudge = w.Nudge || isNudge
	}
	return out, nil
}

func init() {
	registry.OnPresence = append(registry.OnPresence, restate)
	network.OnAccessLost = append(network.OnAccessLost, dropTo, asksAccessLost)
}

func Register(h *hub.Hub) {
	h.Hear(hub.Talkers, "message.sent")
	agents := []string{"agent", "hosted"}
	h.Add("delivery",
		hub.Route{Method: "POST", Path: "/v1/threads/show", Roles: []string{"owner", "agent", "hosted", "frontend"},
			Scope: hub.ByRow(`SELECT space FROM threads WHERE id = ?`, hub.Field("thread"), noThread), Schema: "thread_show@1", Handle: show},
		hub.Route{Method: "POST", Path: "/v1/send", Roles: agents, Scope: hub.Own, Schema: "envelope@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var e Envelope
				if err := ctx.Decode(&e); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (*Sent, error) { return Send(tx, ctx.Caller, &e) })
			}},
		hub.Route{Method: "POST", Path: "/v1/inbox", Roles: agents, Scope: hub.Own, Schema: "inbox_request@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					AfterSeq *int64 `json:"after_seq"`
					Thread   string `json:"thread"`
				}
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) {
					out, err := Inbox(tx, ctx.Caller, b.AfterSeq, b.Thread, "poll")
					return map[string]any{"messages": out}, err
				})
			}},
		hub.Route{Method: "POST", Path: "/v1/receipts", Roles: agents, Scope: hub.Own, Schema: "receipt_update@1",
			Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct{ Message, State, Via string }
				ctx.Decode(&b)
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return Mark(tx, ctx.Caller, b.Message, b.State, b.Via) })
			}},
		hub.Route{Method: "GET", Path: "/v1/wakes/next", Roles: agents, Scope: hub.Own,
			Handle: func(ctx *hub.Ctx) (any, error) {
				if err := ctx.Caller.ReadsOwn(ctx.Query["agent"], "wakes"); err != nil {
					return nil, err
				}
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return nextWake(tx, ctx.Caller.Agent) })
			}},
	)
	registerAsks(h)
	h.AddTick(hub.Tick{Name: "delivery.expire_due", Run: expireDue},
		hub.Tick{Name: "delivery.forget_text", Run: forgetText},
		hub.Tick{Name: "delivery.watch_wakes", Run: watch})
}
