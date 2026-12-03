-- Remote MCP: the claim of each task a hosted agent works on through pastor_task. Pastor keeps the claim so the
-- agent never sees it; it ends when the task's controller changes.
CREATE TABLE tool_claims (
    agent TEXT NOT NULL REFERENCES agents(id),
    task TEXT NOT NULL REFERENCES tasks(id),
    claim TEXT NOT NULL,
    PRIMARY KEY (agent, task)
);
CREATE TRIGGER tool_claims_end_with_the_claim AFTER UPDATE OF controller ON tasks
WHEN NEW.controller IS NOT OLD.controller
BEGIN
    DELETE FROM tool_claims WHERE task = NEW.id;
END;
