-- Webhooks: each wake the hub posts (or will post) to a hosted agent, one pending per agent and thread.
CREATE TABLE webhook_posts (
    id INTEGER PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    thread TEXT NOT NULL REFERENCES threads(id),
    messages TEXT NOT NULL DEFAULT '[]',
    reply_by_ms INTEGER,
    nudge INTEGER NOT NULL DEFAULT 0 CHECK (nudge IN (0, 1)),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at_ms INTEGER NOT NULL,
    outcome TEXT CHECK (outcome IN ('sent', 'failed')),
    done_ms INTEGER,
    created_ms INTEGER NOT NULL,
    CHECK ((outcome IS NULL) = (done_ms IS NULL))
);
CREATE UNIQUE INDEX webhook_posts_one_pending ON webhook_posts(agent, thread) WHERE outcome IS NULL;
CREATE INDEX webhook_posts_due ON webhook_posts(next_at_ms) WHERE outcome IS NULL;
CREATE TRIGGER webhook_posts_attempts_never_decrease BEFORE UPDATE OF attempts ON webhook_posts
WHEN NEW.attempts < OLD.attempts
BEGIN
    SELECT RAISE(ABORT, 'wake attempts never decrease');
END;
