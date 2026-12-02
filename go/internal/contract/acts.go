package contract

// ActsByMode is the acts each decision mode allows, from the checked model: the hub refuses any other act with
// 409 act_not_allowed. It is protocol vocabulary, so both the hub that enforces it and the laptop's negotiator
// that speaks it read it here.
var ActsByMode = map[string][]string{
	"peers":      {"share_context", "propose", "counter", "accept", "amend", "withdraw", "escalate", "change_mode"},
	"debate":     {"share_context", "argue", "concede", "change_mode"},
	"first_come": {"share_context", "suggest", "adopt", "reject", "decide", "change_mode"},
	"pareto":     {"share_context"},
}

// Acts is every act some mode allows.
var Acts = func() map[string]bool {
	out := map[string]bool{}
	for _, acts := range ActsByMode {
		for _, a := range acts {
			out[a] = true
		}
	}
	return out
}()
