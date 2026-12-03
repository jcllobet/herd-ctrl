package contract

// TaskShown are the fields of a task an agent acts on. The claim, the epoch, the lease, the slice and the
// snapshot ids are Pastor's own bookkeeping: they cost an agent context and it can do nothing with them. It is
// agent-facing vocabulary, so every tool surface reads it here.
var TaskShown = []string{"id", "title", "text", "state", "controller", "question", "result", "paused", "handoff"}

// AgentTask is a task as a tool answers it to an agent.
func AgentTask(task map[string]any) map[string]any {
	out := map[string]any{}
	for _, field := range TaskShown {
		if v, ok := task[field]; ok {
			out[field] = v
		}
	}
	return out
}
