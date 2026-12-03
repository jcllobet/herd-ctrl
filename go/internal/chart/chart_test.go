package chart

import "testing"

func TestEveryChartIsWellFormed(t *testing.T) {
	for _, name := range Names() {
		c := Load(name)
		states := map[string]bool{}
		for _, s := range c.States {
			states[s] = true
		}
		if !states[c.Initial] {
			t.Errorf("%s: initial %q is not a state", name, c.Initial)
		}
		for _, f := range c.Final {
			if len(c.Transitions[f]) != 0 {
				t.Errorf("%s: final state %q has moves", name, f)
			}
		}
		for from, moves := range c.Transitions {
			if !states[from] {
				t.Errorf("%s: %q is not a state", name, from)
			}
			for ev, to := range moves {
				if !states[to] {
					t.Errorf("%s: %s --%s--> %q is not a state", name, from, ev, to)
				}
			}
		}
	}
}

func TestMoveRefusesWhatTheChartDoesNotAllow(t *testing.T) {
	c := Load("receipt")
	if to, err := c.Move("sent", "DELIVER"); err != nil || to != "delivered" {
		t.Fatalf("sent DELIVER: %v %v", to, err)
	}
	if _, err := c.Move("acked", "DELIVER"); err == nil {
		t.Fatal("acked DELIVER should be refused")
	}
}
