package negotiator

import (
	"encoding/json"
	"slices"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
)

type M = map[string]any

var (
	planActs        = map[string]bool{"propose": true, "counter": true, "amend": true, "argue": true, "suggest": true, "decide": true}
	proposals       = []string{"propose", "counter", "amend"}
	beforeResolving = []string{"open", "context"}
)

// Said is one act already in the decision: its message id, who said it, the act, its text and its data blocks.
type Said struct {
	ID   string `json:"id"`
	By   string `json:"by"`
	Act  string `json:"act"`
	Text string `json:"text"`
	Data []any  `json:"data"`
}

// Turn is the acts a party may take now, and the proposal or suggestion it would answer.
type Turn struct {
	Acts    []string
	Answers *Said
}

var wait = Turn{}

func str(v any) string { s, _ := v.(string); return s }

func obj(v any) M { m, _ := v.(M); return m }

func list(v any) []any { l, _ := v.([]any); return l }

func num(v any) float64 {
	switch n := v.(type) {
	case float64:
		return n
	case int:
		return float64(n)
	case int64:
		return float64(n)
	case json.Number:
		f, _ := n.Float64()
		return f
	}
	return 0
}

func texts(v any) []string {
	var out []string
	for _, item := range list(v) {
		out = append(out, str(item))
	}
	return out
}

func firstMover(standing []string) string {
	for _, agent := range standing {
		if strings.Contains(agent, "#") {
			return agent
		}
	}
	if len(standing) == 0 {
		return ""
	}
	return standing[0]
}

func quotaUsed(decision M, me string) float64 { return num(obj(decision["quota_used"])[me]) }

func budget(decision M, key string) float64 { return num(obj(decision["budget"])[key]) }

func left(decision M, me string) bool {
	return quotaUsed(decision, me) < budget(decision, "per_party_messages")
}

func peers(decision M, said []Said, me string) Turn {
	var table *Said
	accepted := map[string]bool{}
	for i := range said {
		s := &said[i]
		switch {
		case slices.Contains(proposals, s.Act):
			table, accepted = s, map[string]bool{}
		case s.Act == "withdraw" && table != nil && s.By == table.By:
			table = nil
		case s.Act == "accept":
			accepted[s.By] = true
		}
	}
	if table == nil {
		if me != firstMover(texts(decision["standing"])) {
			return wait
		}
		if left(decision, me) {
			return Turn{Acts: []string{"propose", "escalate"}}
		}
		return Turn{Acts: []string{"escalate"}}
	}
	if table.By == me || accepted[me] {
		return wait
	}
	if left(decision, me) {
		return Turn{[]string{"accept", "counter", "escalate"}, table}
	}
	return Turn{[]string{"accept", "escalate"}, table}
}

func firstCome(decision M, said []Said, me string) Turn {
	if me != str(decision["controller"]) {
		return wait
	}
	for _, s := range said {
		if s.By == me && s.Act == "decide" {
			return wait
		}
	}
	var waiting *Said
	for i := range said {
		switch said[i].Act {
		case "suggest":
			waiting = &said[i]
		case "adopt", "reject":
			waiting = nil
		}
	}
	if waiting != nil {
		return Turn{[]string{"adopt", "reject"}, waiting}
	}
	return Turn{Acts: []string{"decide"}}
}

func debate(decision M, said []Said, me string) Turn {
	standing := texts(decision["standing"])
	if !slices.Contains(standing, me) {
		return wait
	}
	argued := map[string]float64{}
	least := -1.0
	for _, p := range standing {
		for _, s := range said {
			if s.By == p && s.Act == "argue" {
				argued[p]++
			}
		}
	}
	for _, p := range standing {
		if least < 0 || argued[p] < least {
			least = argued[p]
		}
	}
	if argued[me] > least || argued[me] >= budget(decision, "rounds") {
		return wait
	}
	for _, p := range standing {
		if p != me && argued[p] == 0 {
			return Turn{Acts: []string{"argue"}}
		}
	}
	return Turn{Acts: []string{"argue", "concede"}}
}

var moves = map[string]func(M, []Said, string) Turn{
	"peers":      peers,
	"first_come": firstCome,
	"debate":     debate,
}

func TurnOf(decision M, said []Said, me string) Turn {
	phase := str(decision["phase"])
	if slices.Contains(beforeResolving, phase) {
		shared := map[string]bool{}
		for _, s := range said {
			if s.Act == "share_context" {
				shared[s.By] = true
			}
		}
		if !shared[me] {
			return Turn{Acts: []string{"share_context"}}
		}
		for _, p := range texts(decision["standing"]) {
			if !shared[p] {
				return wait
			}
		}
	} else if phase != "resolving" {
		return wait
	}
	// A mode with no move of its own, such as pareto, waits.
	mode := str(decision["mode"])
	move, ok := moves[mode]
	if !ok {
		return wait
	}
	t := move(decision, said, me)
	var acts []string
	for _, a := range t.Acts {
		if slices.Contains(contract.ActsByMode[mode], a) {
			acts = append(acts, a)
		}
	}
	t.Acts = acts
	return t
}
