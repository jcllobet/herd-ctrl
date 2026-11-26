PRAGMA defer_foreign_keys = ON;

CREATE TABLE asks (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    repo TEXT,
    asker TEXT NOT NULL REFERENCES agents(id),
    asked TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL CHECK (state IN ('posted', 'refused', 'at_daemon', 'answering', 'answered', 'expired')),
    reason TEXT,
    thread TEXT REFERENCES threads(id),
    question TEXT REFERENCES messages(id),
    answer TEXT REFERENCES messages(id),
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((repo IS NULL) = (space = 'network')),
    CHECK ((state = 'refused') = (thread IS NULL)),
    CHECK ((state = 'answered') = (answer IS NOT NULL))
);
CREATE INDEX asks_open ON asks(state, deadline_ms) WHERE state IN ('posted', 'at_daemon', 'answering');
CREATE INDEX asks_by_asker ON asks(asker, thread);

CREATE TABLE wakes_next (
    id TEXT PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    space TEXT NOT NULL,
    thread TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('message', 'resume', 'ask')),
    message TEXT,
    task TEXT REFERENCES tasks(id),
    ask TEXT REFERENCES asks(id),
    due_ms INTEGER,
    state TEXT NOT NULL CHECK (state IN ('queued', 'handed', 'claimed', 'expired')),
    deliveries INTEGER NOT NULL DEFAULT 0 CHECK (deliveries >= 0),
    retry_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    claimed_ms INTEGER,
    FOREIGN KEY (message, agent) REFERENCES receipts(message, recipient),
    CHECK ((reason = 'message') = (message IS NOT NULL AND task IS NULL AND ask IS NULL)),
    CHECK ((reason = 'resume') = (task IS NOT NULL AND message IS NULL AND ask IS NULL AND due_ms IS NOT NULL)),
    CHECK ((reason = 'ask') = (ask IS NOT NULL AND message IS NULL AND task IS NULL)),
    CHECK ((state = 'claimed') = (claimed_ms IS NOT NULL))
);
INSERT INTO wakes_next(id, agent, space, thread, reason, message, task, due_ms, state, deliveries, retry_ms, deadline_ms,
                       created_ms, claimed_ms)
    SELECT id, agent, space, thread, reason, message, task, due_ms, state, deliveries, retry_ms, deadline_ms,
           created_ms, claimed_ms FROM wakes;
DROP TABLE wakes;
ALTER TABLE wakes_next RENAME TO wakes;
CREATE UNIQUE INDEX wakes_one_per_receipt ON wakes(message, agent) WHERE message IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_reset ON wakes(task, due_ms) WHERE task IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_ask ON wakes(ask) WHERE ask IS NOT NULL;
CREATE INDEX wakes_open ON wakes(state, retry_ms) WHERE state IN ('queued', 'handed');
CREATE INDEX wakes_by_agent ON wakes(agent, state);
