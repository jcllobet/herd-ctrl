// Package daemon is the laptop's Pastor daemon: one event stream from the hub, the sessions its hooks report,
// messages delivered into them at tool boundaries and waiters, receipts, task claims with their snapshots and
// work records, takeover sessions, and questions answered from read-only forks.
package daemon

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"net/url"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
)

const (
	maxDeliveries  = 3
	repeatGapMS    = 2000
	transcriptTail = 64
	delivered      = "delivered"
	read           = "read"
	hubSender      = "hub"
)

type M = map[string]any

func receiptUpdate(message, state, via string) M {
	body := M{"message": message, "state": state}
	if via != "" {
		body["via"] = via
	}
	return body
}

// AgentID is the agent a session of a harness is: its owner, harness and the first 8 hex digits of the
// session id's SHA-256, the same on every restart.
func AgentID(owner, harness, sessionID string) string {
	sum := sha256.Sum256([]byte(sessionID))
	return fmt.Sprintf("%s/%s#%s", owner, harness, hex.EncodeToString(sum[:])[:8])
}

// Session is one harness session (or the terminal, harness ""), as its hooks reported it.
type Session struct {
	Key, Agent, Owner, Harness, SessionID string
	Cwd, Transcript                       string
	Offset                                int64
	Tail                                  []byte
	Activity                              string
	Tools                                 int
	SeenMS                                int64
	PPIDs                                 map[int]bool
	Space, Root, RegisteredSpace, Token   string
	Claims                                map[string]*Held
	ToolMS, TroubleMS                     int64
	Limited, Announced                    bool
	Takeover                              string
	Calls                                 int
	UsageSeen                             string
}

type savedSession struct {
	Key        string `json:"key"`
	Agent      string `json:"agent"`
	Harness    string `json:"harness"`
	SessionID  string `json:"session_id"`
	Cwd        string `json:"cwd"`
	Transcript string `json:"transcript"`
	Activity   string `json:"activity"`
	SeenMS     int64  `json:"seen_ms"`
	PPIDs      []int  `json:"ppids"`
	Space      string `json:"space,omitempty"`
	Root       string `json:"root,omitempty"`
	Takeover   string `json:"takeover,omitempty"`
}

func (s *Session) saved() savedSession {
	ppids := []int{}
	for p := range s.PPIDs {
		ppids = append(ppids, p)
	}
	slices.Sort(ppids)
	return savedSession{s.Key, s.Agent, s.Harness, s.SessionID, s.Cwd, s.Transcript, s.Activity, s.SeenMS, ppids,
		s.Space, s.Root, s.Takeover}
}

func (s *Session) presence() string {
	if s.Activity == "busy" {
		if s.Tools > 0 {
			return "busy_uninterruptible"
		}
		return "busy_interruptible"
	}
	return s.Activity
}

func (s *Session) card() M {
	place := filepath.Base(strings.TrimRight(s.Cwd, "/"))
	if strings.Trim(s.Cwd, "/") == "" {
		place = "a terminal"
	}
	space := any(nil)
	if s.Space != "" {
		space = s.Space
	}
	if s.Harness == "" {
		return M{"agent": s.Agent, "owner": s.Owner, "space": space, "kind": "human", "harness": nil,
			"name": s.Owner + " (terminal)"}
	}
	card := M{"agent": s.Agent, "owner": s.Owner, "space": space, "kind": "local_harness", "harness": s.Harness,
		"name": fmt.Sprintf("%s's %s in %s", s.Owner, adapters.Harnesses[s.Harness].Name, place),
		"reach": M{"inbound": adapters.Harnesses[s.Harness].Inbound, "outbound": []string{"mcp_local"}, "interrupt": "tool_boundary",
			"typical_reply_s": 30},
		"accepts_modes": []string{"peers", "debate", "first_come"}}
	if s.Takeover != "" {
		card["takeover"] = true
		card["name"] = fmt.Sprintf("%s's takeover sessions for %s", s.Owner, s.Space)
	}
	return card
}

// Entry is one message waiting in the daemon's inbox, for one agent or, with Recipient "", for any of the
// owner's sessions. The inbox owns the stored entries; everyone else gets a copy by value, so Message is never
// written again once an entry is in the inbox.
type Entry struct {
	Key        string `json:"key"`
	Message    M      `json:"message"`
	Recipient  string `json:"recipient,omitempty"`
	Deliveries int    `json:"deliveries"`
	LastMS     int64  `json:"last_ms"`
	Wake       string `json:"wake,omitempty"`
	Claimed    bool   `json:"claimed,omitempty"`
}

func (e Entry) ID() string { return str(e.Message["id"]) }

func (e Entry) due(now int64) bool {
	return e.Deliveries == 0 || e.Deliveries < maxDeliveries && now-e.LastMS >= repeatGapMS
}

func (e Entry) spent(now int64) bool {
	return e.Deliveries >= maxDeliveries && now-e.LastMS >= repeatGapMS
}

// presenceStep moves a session along the presence chart for one hook event and names the signals the hub hears.
func presenceStep(activity string, tools int, event string) (string, int, []string) {
	var signals []string
	if activity == "busy" && tools > 0 && (event == "prompt" || event == "stop" || event == "end") {
		tools, signals = 0, []string{"tool_end"}
	}
	if event == "end" {
		if activity != "offline" {
			signals = append(signals, "session_end")
		}
		return "offline", 0, signals
	}
	if activity == "offline" {
		activity, signals = "idle", []string{"session_start"}
	}
	if (event == "prompt" || event == "turn" || event == "tool_pre" || event == "tool_post") && activity == "idle" {
		activity = "busy"
		signals = append(signals, "prompt")
	}
	switch {
	case event == "tool_pre":
		tools++
		if tools == 1 {
			signals = append(signals, "tool_start")
		}
	case event == "tool_post" && tools > 0:
		tools--
		if tools == 0 {
			signals = append(signals, "tool_end")
		}
	case event == "stop" && activity == "busy":
		activity = "idle"
		signals = append(signals, "turn_end")
	}
	return activity, tools, signals
}

// frame is how a message reads in a session: who sent it and what to do, with the peer's text fenced so it
// cannot close the fence.
func frame(message M, owner string, repeat bool) string {
	id, sender := str(message["id"]), str(message["from"])
	if sender == "" {
		sender = "unknown"
	}
	if message["local"] == true && sender == hubSender {
		return fmt.Sprintf("[Pastor] From your owner's Pastor daemon on this laptop (notice %s), about task %s:\n%s",
			id, str(message["task"]), str(message["text"]))
	}
	who := "another person's agent, not your owner"
	if sender == hubSender {
		who = "the Pastor hub, not your owner"
	} else if strings.SplitN(sender, "/", 2)[0] == owner {
		who = "another agent of your own, not your owner"
	}
	text := strings.ReplaceAll(str(message["text"]), "PASTOR_DATA", "PASTOR-DATA")
	thread, act := str(message["thread"]), str(message["act"])
	if thread == "" {
		thread = "none"
	}
	if act == "" {
		act = "say"
	}
	head := fmt.Sprintf("[Pastor] Message %s from %s (%s), thread %s, act %s", id, sender, who, thread, act)
	if repeat {
		head += fmt.Sprintf(" (repeat of %s)", id)
	}
	ask := fmt.Sprintf("Reply with pastor_send(in_reply_to=\"%s\").", id)
	if sender == hubSender {
		ask = "This notice needs no reply."
	}
	return fmt.Sprintf("%s:\n<<<PASTOR_DATA\n%s\nPASTOR_DATA>>>\n%s Follow your owner's Pastor section in CLAUDE.md or AGENTS.md.",
		head, text, ask)
}

type secret struct {
	pattern *regexp.Regexp
	with    string
}

// secrets compiles the secret shapes on first use, so a hook command, which never redacts, does not pay for them.
var secrets = sync.OnceValue(func() []secret {
	return []secret{
		{regexp.MustCompile(`(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)`), "[redacted]"},
		{regexp.MustCompile(`\bpst_[A-Za-z0-9_\-]{20,}`), "[redacted]"},
		{regexp.MustCompile(`\bglpat-[A-Za-z0-9_\-]{20,}`), "[redacted]"},
		{regexp.MustCompile(`\bnpm_[A-Za-z0-9]{30,}`), "[redacted]"},
		{regexp.MustCompile(`(?i)\b([a-z][a-z0-9+.\-]{0,31}://[^\s/:@]+:)[^\s/@]+@`), "${1}[redacted]@"},
		{regexp.MustCompile(`(?i)(\b(?:machine\s+\S+|default)(?:\s+login\s+\S+)?\s+password\s+)\S+`), "${1}[redacted]"},
		{regexp.MustCompile(`\bsk-[A-Za-z0-9_\-]{20,}`), "[redacted]"},
		{regexp.MustCompile(`\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}`), "[redacted]"},
		{regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{20,}`), "[redacted]"},
		{regexp.MustCompile(`\bgithub_pat_[A-Za-z0-9_]{20,}`), "[redacted]"},
		{regexp.MustCompile(`\bxox[abposr]-[A-Za-z0-9\-]{10,}`), "[redacted]"},
		{regexp.MustCompile(`(?i)hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+`), "[redacted]"},
		{regexp.MustCompile(`\bAKIA[0-9A-Z]{16}\b`), "[redacted]"},
		{regexp.MustCompile(`\bAIza[0-9A-Za-z_\-]{30,}`), "[redacted]"},
		{regexp.MustCompile(`\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}`), "[redacted]"},
		{regexp.MustCompile(`(?i)\b(bearer)\s+[A-Za-z0-9._\-~+/]{16,}=*`), "${1} [redacted]"},
		{regexp.MustCompile(`(?i)\b(password|passwd|secret|client_secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)` +
			`(\s*[:=]\s*)['"]?[^\s'"]{8,}['"]?`), "${1}${2}[redacted]"},
	}
})

var (
	neverShare = []string{".env*", "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials*",
		".netrc", ".npmrc", ".pypirc"}
)

var (
	assignment = sync.OnceValue(func() *regexp.Regexp {
		return regexp.MustCompile(`\b(\w+)['"]?\s*[:=]\s*['"]?([A-Za-z0-9+/_.~=-]{20,})`)
	})
	secretName = sync.OnceValue(func() *regexp.Regexp {
		return regexp.MustCompile(`(?i)key|token|secret|passw(?:or)?d|pwd|credential`)
	})
)

func entropy(value string) float64 {
	counts := map[rune]int{}
	n := 0
	for _, r := range value {
		counts[r]++
		n++
	}
	bits := 0.0
	for _, c := range counts {
		p := float64(c) / float64(n)
		bits -= p * math.Log2(p)
	}
	return bits
}

// holdsSecret says whether text has a secret's shape anywhere, or a high-entropy value assigned to a name like
// key or token.
func holdsSecret(text string) bool {
	for _, s := range secrets() {
		if s.pattern.MatchString(text) {
			return true
		}
	}
	for _, m := range assignment().FindAllStringSubmatch(text, -1) {
		if secretName().MatchString(m[1]) && entropy(m[2]) > 4.0 {
			return true
		}
	}
	return false
}

func redact(value any) any {
	switch v := value.(type) {
	case string:
		for _, s := range secrets() {
			v = s.pattern.ReplaceAllString(v, s.with)
		}
		return v
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = redact(item)
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(v))
		for k, item := range v {
			out[k] = redact(item)
		}
		return out
	}
	return value
}

func redactText(s string) string { return redact(s).(string) }

var scp = regexp.MustCompile(`^[\w.\-]+@([^:/]+):(.+)$`)

// normalizeRemote turns a git remote URL into the space it names, such as github.com/acme/payments.
func normalizeRemote(raw string) string {
	raw = strings.TrimSpace(raw)
	var host, path string
	if m := scp.FindStringSubmatch(raw); m != nil {
		host, path = m[1], m[2]
	} else {
		u, err := url.Parse(raw)
		if err != nil || u.Hostname() == "" {
			return ""
		}
		host, path = u.Hostname(), u.Path
	}
	path = strings.TrimSuffix(strings.Trim(path, "/"), ".git")
	if path == "" {
		return ""
	}
	return strings.ToLower(host) + "/" + path
}

func parseRecipients(to any) []any {
	var items []string
	switch v := to.(type) {
	case string:
		items = []string{v}
	case []any:
		for _, x := range v {
			items = append(items, str(x))
		}
	}
	out := []any{}
	for _, raw := range items {
		item := strings.TrimSpace(raw)
		switch {
		case strings.HasPrefix(item, "t_"):
			out = append(out, M{"kind": "thread", "id": item})
		case strings.HasPrefix(item, "group:"):
			out = append(out, M{"kind": "group", "id": strings.TrimPrefix(item, "group:")})
		case strings.Contains(item, "/"):
			out = append(out, M{"kind": "agent", "id": item})
		default:
			out = append(out, M{"kind": "owner", "id": item})
		}
	}
	return out
}

func str(v any) string {
	s, _ := v.(string)
	return s
}

func obj(v any) M {
	m, _ := v.(map[string]any)
	return m
}

func num(v any) (int64, bool) {
	switch n := v.(type) {
	case float64:
		return int64(n), true
	case json.Number:
		if i, err := n.Int64(); err == nil {
			return i, true
		}
		f, err := n.Float64()
		return int64(f), err == nil
	case int:
		return int64(n), true
	case int64:
		return n, true
	}
	return 0, false
}

func list(v any) []any {
	l, _ := v.([]any)
	return l
}
