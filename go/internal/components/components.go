// Package components wires every hub component into one hub, lowest layer first.
package components

import (
	"github.com/jcllobet/pastor-ai/go/internal/conflicts"
	"github.com/jcllobet/pastor-ai/go/internal/decisions"
	"github.com/jcllobet/pastor-ai/go/internal/delivery"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/intents"
	"github.com/jcllobet/pastor-ai/go/internal/mcp"
	"github.com/jcllobet/pastor-ai/go/internal/network"
	"github.com/jcllobet/pastor-ai/go/internal/registry"
	_ "github.com/jcllobet/pastor-ai/go/internal/reports" // its init reports on every decision
	"github.com/jcllobet/pastor-ai/go/internal/tasks"
	"github.com/jcllobet/pastor-ai/go/internal/watcher"
	"github.com/jcllobet/pastor-ai/go/internal/webhooks"
)

func Register(h *hub.Hub) {
	registry.Register(h)
	network.Register(h)
	delivery.Register(h)
	webhooks.Register(h)
	tasks.Register(h)
	intents.Register(h)
	decisions.Register(h)
	conflicts.Register(h)
	watcher.Register(h)
	mcp.Register(h)
}
