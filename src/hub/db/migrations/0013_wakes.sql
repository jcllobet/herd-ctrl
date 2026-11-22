PRAGMA defer_foreign_keys = ON;

CREATE TABLE receipts_next (
    message TEXT NOT NULL REFERENCES messages(id),
    recipient TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL DEFAULT 'sent'
        CHECK (state IN ('sent', 'delivered', 'read', 'acked', 'expired', 'unanswered', 'dropped')),
    via TEXT CHECK (via IN ('tool_boundary_hook', 'rewake_waiter', 'linger_hook', 'steer', 'webhook', 'poll', 'frontend',
                            'resume')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    nudged INTEGER NOT NULL DEFAULT 0 CHECK (nudged IN (0, 1)),
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY (message, recipient)
);
INSERT INTO receipts_next SELECT message, recipient, state, via, attempts, nudged, updated_ms FROM receipts;
DROP TABLE receipts;
ALTER TABLE receipts_next RENAME TO receipts;
CREATE INDEX receipts_by_recipient ON receipts(recipient, state);
CREATE INDEX receipts_open ON receipts(state, updated_ms) WHERE state IN ('sent', 'delivered', 'read');

ALTER TABLE agents ADD COLUMN usage TEXT NOT NULL DEFAULT 'ok' CHECK (usage IN ('ok', 'limited'));
ALTER TABLE agents ADD COLUMN usage_resets_ms INTEGER;
ALTER TABLE agents ADD COLUMN usage_source TEXT;

ALTER TABLE wakes RENAME TO webhook_posts;

CREATE TABLE wakes (
    id TEXT PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    space TEXT NOT NULL,
    thread TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('message', 'resume')),
    message TEXT,
    task TEXT REFERENCES tasks(id),
    due_ms INTEGER,
    state TEXT NOT NULL CHECK (state IN ('queued', 'handed', 'claimed', 'expired')),
    deliveries INTEGER NOT NULL DEFAULT 0 CHECK (deliveries >= 0),
    retry_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    claimed_ms INTEGER,
    FOREIGN KEY (message, agent) REFERENCES receipts(message, recipient),
    CHECK ((reason = 'message') = (message IS NOT NULL AND task IS NULL)),
    CHECK ((reason = 'resume') = (task IS NOT NULL AND message IS NULL AND due_ms IS NOT NULL)),
    CHECK ((state = 'claimed') = (claimed_ms IS NOT NULL))
);
CREATE UNIQUE INDEX wakes_one_per_receipt ON wakes(message, agent) WHERE message IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_reset ON wakes(task, due_ms) WHERE task IS NOT NULL;
CREATE INDEX wakes_open ON wakes(state, retry_ms) WHERE state IN ('queued', 'handed');
CREATE INDEX wakes_by_agent ON wakes(agent, state);

ALTER TABLE work_records ADD COLUMN claim_hash TEXT;
