-- Delivery: threads and their messages (ordered by a per-thread seq), a receipt per recipient, wakes for
-- sessions behind a daemon, and questions answered by a fork.
CREATE TABLE threads (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    app TEXT NOT NULL CHECK (app IN ('chat', 'task', 'coding.conflict', 'discuss')),
    topic TEXT NOT NULL,
    opened_by TEXT NOT NULL REFERENCES agents(id),
    created_ms INTEGER NOT NULL,
    closed_ms INTEGER
);
CREATE INDEX threads_by_space ON threads(space, created_ms);

CREATE TABLE participants (
    thread TEXT NOT NULL REFERENCES threads(id),
    agent TEXT NOT NULL REFERENCES agents(id),
    role TEXT NOT NULL CHECK (role IN ('party', 'observer')),
    joined_ms INTEGER NOT NULL,
    left_ms INTEGER,
    PRIMARY KEY (thread, agent)
);
CREATE INDEX participants_by_agent ON participants(agent, thread);

CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    thread TEXT NOT NULL REFERENCES threads(id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    sender TEXT NOT NULL REFERENCES agents(id),
    act TEXT NOT NULL,
    urgency TEXT NOT NULL CHECK (urgency IN ('interrupt', 'normal', 'low')),
    in_reply_to TEXT,
    reply_by_ms INTEGER,
    ttl_ms INTEGER,
    sent_ms INTEGER NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (thread, seq)
);
CREATE INDEX messages_by_reply ON messages(in_reply_to) WHERE in_reply_to IS NOT NULL;

CREATE TABLE receipts (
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
CREATE INDEX receipts_by_recipient ON receipts(recipient, state);
CREATE INDEX receipts_open ON receipts(state, updated_ms) WHERE state IN ('sent', 'delivered', 'read');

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

-- task and handoff name rows of later layers (tasks, watcher), so they carry no foreign key here.
CREATE TABLE wakes (
    id TEXT PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    space TEXT NOT NULL,
    thread TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('message', 'resume', 'ask', 'handoff')),
    message TEXT,
    task TEXT,
    ask TEXT REFERENCES asks(id),
    handoff TEXT,
    due_ms INTEGER,
    state TEXT NOT NULL CHECK (state IN ('queued', 'handed', 'claimed', 'expired')),
    deliveries INTEGER NOT NULL DEFAULT 0 CHECK (deliveries >= 0),
    retry_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    claimed_ms INTEGER,
    FOREIGN KEY (message, agent) REFERENCES receipts(message, recipient),
    CHECK ((reason = 'message') = (message IS NOT NULL AND task IS NULL AND ask IS NULL AND handoff IS NULL)),
    CHECK ((reason = 'resume') = (task IS NOT NULL AND message IS NULL AND ask IS NULL AND handoff IS NULL
                                  AND due_ms IS NOT NULL)),
    CHECK ((reason = 'ask') = (ask IS NOT NULL AND message IS NULL AND task IS NULL AND handoff IS NULL)),
    CHECK ((reason = 'handoff') = (handoff IS NOT NULL AND task IS NOT NULL AND message IS NULL AND ask IS NULL)),
    CHECK ((state = 'claimed') = (claimed_ms IS NOT NULL))
);
CREATE UNIQUE INDEX wakes_one_per_receipt ON wakes(message, agent) WHERE message IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_reset ON wakes(task, due_ms) WHERE reason = 'resume';
CREATE UNIQUE INDEX wakes_one_per_ask ON wakes(ask) WHERE ask IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_handoff ON wakes(handoff) WHERE handoff IS NOT NULL;
CREATE INDEX wakes_open ON wakes(state, retry_ms) WHERE state IN ('queued', 'handed');
CREATE INDEX wakes_by_agent ON wakes(agent, state);

-- Ids the hub derives (threads, notices, questions) are keyed with this secret, so nobody can predict them.
INSERT OR IGNORE INTO hub_secret(id, secret) VALUES (1, lower(hex(randomblob(32))));

-- The event log is append only. Delivery is the one writer that changes an event: it forgets the text of a
-- message once the text is no longer needed for delivery.
CREATE TRIGGER events_append_only_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append only');
END;
CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events
WHEN NEW.id IS NOT OLD.id OR NEW.space IS NOT OLD.space OR NEW.at_ms IS NOT OLD.at_ms OR NEW.type IS NOT OLD.type
    OR NEW.actor IS NOT OLD.actor OR NEW.thread IS NOT OLD.thread
    OR json_remove(NEW.data, '$.text') IS NOT json_remove(OLD.data, '$.text')
BEGIN
    SELECT RAISE(ABORT, 'events are append only, but for the text delivery forgets');
END;
