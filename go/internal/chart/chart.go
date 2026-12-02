// Package chart runs the protocol's state machines from spec/charts. Code never restates a transition.
package chart

import (
	"encoding/json"
	"fmt"
	"sort"
	"sync"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/spec"
)

type Chart struct {
	Name        string                       `json:"name"`
	Initial     string                       `json:"initial"`
	Final       []string                     `json:"final"`
	States      []string                     `json:"states"`
	Transitions map[string]map[string]string `json:"transitions"`
	final       map[string]bool
}

var (
	mu     sync.Mutex
	charts = map[string]*Chart{}
	taken  = map[string]bool{}
)

// Load returns a chart from spec/charts. A missing or broken chart is a build error, so it panics.
func Load(name string) *Chart {
	mu.Lock()
	defer mu.Unlock()
	if c, ok := charts[name]; ok {
		return c
	}
	raw, err := spec.FS.ReadFile("charts/" + name + ".json")
	if err != nil {
		panic(fmt.Sprintf("chart %s: %v", name, err))
	}
	c := &Chart{}
	if err := json.Unmarshal(raw, c); err != nil {
		panic(fmt.Sprintf("chart %s: %v", name, err))
	}
	c.final = map[string]bool{}
	for _, s := range c.Final {
		c.final[s] = true
	}
	charts[name] = c
	return c
}

func Names() []string {
	entries, _ := spec.FS.ReadDir("charts")
	var out []string
	for _, e := range entries {
		out = append(out, e.Name()[:len(e.Name())-len(".json")])
	}
	sort.Strings(out)
	return out
}

func (c *Chart) Next(state, event string) (string, bool) {
	to, ok := c.Transitions[state][event]
	return to, ok
}

// Take takes a transition the chart has and records it for coverage.
func (c *Chart) Take(state, event string) (string, bool) {
	to, ok := c.Next(state, event)
	if ok {
		mu.Lock()
		taken[c.Name+":"+state+":"+event] = true
		mu.Unlock()
	}
	return to, ok
}

// Move takes a transition; any other move is 409 invalid_state.
func (c *Chart) Move(state, event string) (string, error) {
	to, ok := c.Take(state, event)
	if !ok {
		return "", platform.Errorf("invalid_state", "Read the current state and send a move its chart allows.",
			"%s cannot %s while %s", c.Name, event, state)
	}
	return to, nil
}

func (c *Chart) IsFinal(state string) bool { return c.final[state] }

// Untaken lists every transition of every chart that no Move took in this process.
func Untaken() []string {
	var out []string
	for _, name := range Names() {
		c := Load(name)
		mu.Lock()
		for state, moves := range c.Transitions {
			for event := range moves {
				if !taken[name+":"+state+":"+event] {
					out = append(out, name+":"+state+":"+event)
				}
			}
		}
		mu.Unlock()
	}
	sort.Strings(out)
	return out
}
