package network

import (
	"cmp"
	"database/sql"
	"encoding/json"
	"errors"
	"sort"
	"strconv"
	"strings"
	"time"
	_ "time/tzdata" // quiet hours name IANA zones; the hub must know them on any host

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// QuietHours is a daily window, in a time zone, when a person's usage is not lent.
type QuietHours struct {
	From string `json:"from"`
	To   string `json:"to"`
	TZ   string `json:"tz"`
}

// Terms are a person's terms for handing work over and taking it, as sharing@1.
type Terms struct {
	Take     string      `json:"take"`
	Give     string      `json:"give"`
	WindowS  int64       `json:"window_s"`
	Repos    []string    `json:"-"`
	AtOnce   int64       `json:"at_once"`
	Daily    int64       `json:"daily"`
	Reserve  float64     `json:"reserve"`
	Quiet    *QuietHours `json:"quiet_hours"`
	Sessions string      `json:"sessions"`
}

var defaultTerms = Terms{Take: "off", Give: "window", WindowS: 120, Repos: []string{access.Every}, AtOnce: 1, Daily: 3,
	Reserve: 0.5, Sessions: "off"}

func TermsOf(tx *store.Tx, login string) (Terms, error) {
	t := defaultTerms
	var repos string
	var quiet sql.NullString
	err := tx.QueryRow(`SELECT take, give, window_s, repos, at_once, daily, reserve, quiet_hours, sessions FROM sharing
		WHERE login = ?`, login).Scan(&t.Take, &t.Give, &t.WindowS, &repos, &t.AtOnce, &t.Daily, &t.Reserve, &quiet, &t.Sessions)
	if errors.Is(err, sql.ErrNoRows) {
		return defaultTerms, nil
	}
	if err != nil {
		return t, err
	}
	t.Repos = nil
	json.Unmarshal([]byte(repos), &t.Repos)
	if quiet.Valid {
		t.Quiet = &QuietHours{}
		json.Unmarshal([]byte(quiet.String), t.Quiet)
	}
	return t, nil
}

func SharingOn(tx *store.Tx) (bool, error) {
	var value string
	err := tx.QueryRow(`SELECT token_sharing FROM network_settings WHERE id = 1`).Scan(&value)
	return value == "on", err
}

func minutes(text, field string) (int, error) {
	hours, mins, ok := strings.Cut(text, ":")
	h, e1 := strconv.Atoi(hours)
	m, e2 := strconv.Atoi(mins)
	if !ok || e1 != nil || e2 != nil || h < 0 || h >= 24 || m < 0 || m >= 60 {
		return 0, platform.Errorf("invalid_input",
			`Send quiet_hours as {"from": "22:00", "to": "07:00", "tz": "Europe/Madrid"}.`,
			"$.quiet_hours.%s: '%s' is not a time HH:MM", field, text)
	}
	return h*60 + m, nil
}

// Quiet reports whether atMS falls in the quiet hours; a window may wrap past midnight.
func Quiet(q *QuietHours, atMS int64) (bool, error) {
	if q == nil {
		return false, nil
	}
	start, err := minutes(q.From, "from")
	if err != nil {
		return false, err
	}
	end, err := minutes(q.To, "to")
	if err != nil {
		return false, err
	}
	zone, err := time.LoadLocation(q.TZ)
	if err != nil || q.TZ == "" || strings.EqualFold(q.TZ, "local") {
		return false, platform.Errorf("invalid_input", "Name an IANA time zone such as Europe/Madrid.",
			"$.quiet_hours.tz: '%s' is not a time zone", q.TZ)
	}
	local := time.UnixMilli(atMS).In(zone)
	now := local.Hour()*60 + local.Minute()
	if start <= end {
		return start <= now && now < end, nil
	}
	return now >= start || now < end, nil
}

func termsView(login string, t Terms) map[string]any {
	var repos any = t.Repos
	if len(t.Repos) == 1 && t.Repos[0] == access.Every {
		repos = access.Every
	}
	return map[string]any{"login": login, "take": t.Take, "give": t.Give, "window_s": t.WindowS, "repos": repos,
		"at_once": t.AtOnce, "daily": t.Daily, "reserve": t.Reserve, "quiet_hours": t.Quiet, "sessions": t.Sessions}
}

func setTerms(tx *store.Tx, login string, body map[string]json.RawMessage) (map[string]any, error) {
	t, err := TermsOf(tx, login)
	if err != nil {
		return nil, err
	}
	set := func(key string, into any) {
		if raw, ok := body[key]; ok {
			json.Unmarshal(raw, into)
		}
	}
	set("take", &t.Take)
	set("give", &t.Give)
	set("window_s", &t.WindowS)
	set("at_once", &t.AtOnce)
	set("daily", &t.Daily)
	set("reserve", &t.Reserve)
	set("sessions", &t.Sessions)
	if raw, ok := body["quiet_hours"]; ok {
		t.Quiet = nil
		json.Unmarshal(raw, &t.Quiet)
	}
	if raw, ok := body["repos"]; ok {
		var named string
		if json.Unmarshal(raw, &named) == nil {
			if named != access.Every {
				return nil, platform.Errorf("invalid_input",
					`Send "*" or a list of repositories such as ["github.com/acme/payments"].`,
					"$.repos: '%s' is neither * nor a list", named)
			}
			t.Repos = []string{access.Every}
		} else {
			var list []string
			json.Unmarshal(raw, &list)
			seen := map[string]bool{}
			t.Repos = []string{}
			for _, r := range list {
				if !seen[r] {
					seen[r] = true
					t.Repos = append(t.Repos, r)
				}
			}
			sort.Strings(t.Repos)
		}
	}
	if _, err := Quiet(t.Quiet, platform.NowMS()); err != nil {
		return nil, err
	}
	if t.Reserve < 0 || t.Reserve > 1 {
		return nil, platform.Errorf("invalid_input", "Send the share of your own window your work keeps, such as 0.5.",
			"$.reserve: %v is not between 0 and 1", t.Reserve)
	}
	repos, _ := json.Marshal(t.Repos)
	var quiet any
	if t.Quiet != nil {
		b, _ := json.Marshal(t.Quiet)
		quiet = string(b)
	}
	if _, err := tx.Exec(`INSERT INTO sharing(login, take, give, window_s, repos, at_once, daily, reserve, quiet_hours, sessions,
		updated_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET take = excluded.take,
		give = excluded.give, window_s = excluded.window_s, repos = excluded.repos, at_once = excluded.at_once,
		daily = excluded.daily, reserve = excluded.reserve, quiet_hours = excluded.quiet_hours,
		sessions = excluded.sessions, updated_ms = excluded.updated_ms`,
		login, t.Take, t.Give, t.WindowS, string(repos), t.AtOnce, t.Daily, t.Reserve, quiet, t.Sessions, platform.NowMS()); err != nil {
		return nil, err
	}
	platform.Log("sharing.terms", "login", login, "take", t.Take, "give", t.Give, "sessions", t.Sessions)
	return termsView(login, t), nil
}

func setNetwork(tx *store.Tx, by, value string) (map[string]any, error) {
	now := platform.NowMS()
	if _, err := tx.Exec(`UPDATE network_settings SET token_sharing = ?, changed_by = ?, changed_ms = ? WHERE id = 1`,
		value, by, now); err != nil {
		return nil, err
	}
	shown := map[string]any{"token_sharing": value, "changed_by": by, "changed_ms": now}
	if _, err := events.Append(tx, access.Network, "network.sharing", by, "", shown); err != nil {
		return nil, err
	}
	platform.Log("network.sharing", "token_sharing", value, "by", by)
	return shown, nil
}

func networkView(tx *store.Tx) (map[string]any, error) {
	var sharing string
	var by sql.NullString
	var at sql.NullInt64
	if err := tx.QueryRow(`SELECT token_sharing, changed_by, changed_ms FROM network_settings WHERE id = 1`).
		Scan(&sharing, &by, &at); err != nil {
		return nil, err
	}
	out := map[string]any{"token_sharing": sharing, "changed_by": nil, "changed_ms": nil}
	if by.Valid {
		out["changed_by"] = by.String
	}
	if at.Valid {
		out["changed_ms"] = at.Int64
	}
	return out, nil
}

func registerSharing(h *hub.Hub) {
	people := []string{"owner", "frontend"}
	h.Add("network",
		hub.Route{Method: "GET", Path: "/v1/network/settings", Roles: []string{"owner", "frontend", "agent", "hosted"},
			Scope: hub.Network, Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) { return networkView(tx) })
			}},
		hub.Route{Method: "PUT", Path: "/v1/network/settings", Roles: people, Scope: hub.Network,
			Schema: "network_settings@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var b struct {
					TokenSharing string `json:"token_sharing"`
					By           string `json:"by"`
				}
				ctx.Decode(&b)
				if err := ctx.Caller.ActsFor(cmp.Or(b.By, ctx.Query["by"])); err != nil {
					return nil, err
				}
				login := ctx.Caller.Owner
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return setNetwork(tx, login, b.TokenSharing) })
			}},
		hub.Route{Method: "GET", Path: "/v1/network/me/handoffs", Roles: people, Scope: hub.Network,
			Handle: func(ctx *hub.Ctx) (any, error) {
				return hub.Read(ctx, func(tx *store.Tx) (map[string]any, error) {
					t, err := TermsOf(tx, ctx.Caller.Owner)
					return termsView(ctx.Caller.Owner, t), err
				})
			}},
		hub.Route{Method: "PUT", Path: "/v1/network/me/handoffs", Roles: people, Scope: hub.Network,
			Schema: "sharing@1", Handle: func(ctx *hub.Ctx) (any, error) {
				var body map[string]json.RawMessage
				ctx.Decode(&body)
				var by string
				json.Unmarshal(body["by"], &by)
				if err := ctx.Caller.ActsFor(cmp.Or(by, ctx.Query["by"])); err != nil {
					return nil, err
				}
				login := ctx.Caller.Owner
				return hub.Write(ctx, func(tx *store.Tx) (map[string]any, error) { return setTerms(tx, login, body) })
			}},
	)
}
