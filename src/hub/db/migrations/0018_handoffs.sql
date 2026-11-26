PRAGMA defer_foreign_keys = ON;

CREATE TABLE tasks_next (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    board_task TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'declined', 'ready', 'working', 'checkin', 'blocked', 'paused',
                                         'offered', 'taken', 'completed', 'failed', 'canceled')),
    controller TEXT REFERENCES agents(id),
    claim_hash TEXT,
    epoch INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    lease_until_ms INTEGER,
    slice_ends_ms INTEGER,
    board_epoch INTEGER,
    board_token TEXT,
    board_until_ms INTEGER,
    paused_by TEXT REFERENCES agents(id),
    paused_reason TEXT CHECK (paused_reason IN ('usage_limit', 'rate_limit', 'session_closed', 'lease_lapsed',
                                                'stopped', 'stalled', 'member_removed', 'access_lost', 'usage_low',
                                                'handed_back')),
    resets_at_ms INTEGER,
    park_deadline_ms INTEGER,
    question TEXT,
    record_seq INTEGER NOT NULL DEFAULT 0 CHECK (record_seq >= 0),
    snapshot_commit TEXT,
    result TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    snapshot_ref TEXT,
    snapshot_taken_ms INTEGER,
    origin TEXT,
    hops INTEGER NOT NULL DEFAULT 0 CHECK (hops >= 0),
    CHECK ((state IN ('working', 'checkin')) = (controller IS NOT NULL)),
    CHECK ((state IN ('paused', 'offered')) = (paused_by IS NOT NULL AND paused_reason IS NOT NULL))
);
INSERT INTO tasks_next SELECT *, NULL, 0 FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_next RENAME TO tasks;
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');

CREATE TRIGGER tool_claims_end_with_the_claim AFTER UPDATE OF controller ON tasks
WHEN NEW.controller IS NOT OLD.controller
BEGIN
    DELETE FROM tool_claims WHERE task = NEW.id;
END;

CREATE TABLE handoffs (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL REFERENCES tasks(id),
    space TEXT NOT NULL,
    pause INTEGER NOT NULL,
    paused_by TEXT NOT NULL,
    owner TEXT NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(id),
    taker TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'claimed', 'vetoed', 'closed', 'expired')),
    give TEXT NOT NULL CHECK (give IN ('auto', 'window', 'ask')),
    why TEXT NOT NULL,
    record_seq INTEGER NOT NULL,
    opens_ms INTEGER,
    deadline_ms INTEGER NOT NULL,
    woken_ms INTEGER,
    ended TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK (agent <> paused_by),
    CHECK ((give = 'ask') OR opens_ms IS NOT NULL)
);
CREATE UNIQUE INDEX handoffs_one_open ON handoffs(task) WHERE state = 'open';
CREATE UNIQUE INDEX handoffs_once_per_pause ON handoffs(task, pause, agent);
CREATE INDEX handoffs_by_state ON handoffs(state, deadline_ms);

CREATE TABLE handoff_notices (
    task TEXT NOT NULL REFERENCES tasks(id),
    pause INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('nobody', 'hops')),
    owner TEXT NOT NULL,
    told_ms INTEGER NOT NULL,
    PRIMARY KEY (task, pause, kind)
);

CREATE TABLE network_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token_sharing TEXT NOT NULL CHECK (token_sharing IN ('on', 'off')),
    changed_by TEXT,
    changed_ms INTEGER
);
INSERT INTO network_settings(id, token_sharing) VALUES (1, 'off');

CREATE TABLE sharing (
    login TEXT PRIMARY KEY,
    take TEXT NOT NULL CHECK (take IN ('on', 'off')),
    give TEXT NOT NULL CHECK (give IN ('auto', 'window', 'ask', 'never')),
    window_s INTEGER NOT NULL CHECK (window_s BETWEEN 0 AND 86400),
    repos TEXT NOT NULL,
    at_once INTEGER NOT NULL CHECK (at_once BETWEEN 0 AND 20),
    daily INTEGER NOT NULL CHECK (daily BETWEEN 0 AND 100),
    reserve REAL NOT NULL CHECK (reserve >= 0 AND reserve <= 1),
    quiet_hours TEXT,
    sessions TEXT NOT NULL CHECK (sessions IN ('on', 'off')),
    updated_ms INTEGER NOT NULL
);

CREATE TABLE takeovers (
    handoff TEXT PRIMARY KEY REFERENCES handoffs(id),
    taker TEXT NOT NULL,
    agent TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    epoch INTEGER NOT NULL,
    origin TEXT NOT NULL,
    claimed_ms INTEGER NOT NULL,
    ended_ms INTEGER,
    ended TEXT
);
CREATE INDEX takeovers_by_taker ON takeovers(taker, claimed_ms);
CREATE UNIQUE INDEX takeovers_one_running ON takeovers(task) WHERE ended_ms IS NULL;

CREATE TABLE usage_accounts (
    owner TEXT NOT NULL,
    harness TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ok', 'low', 'limited')),
    utilization REAL CHECK (utilization IS NULL OR (utilization >= 0 AND utilization <= 1)),
    window TEXT,
    resets_at_ms INTEGER,
    source TEXT NOT NULL,
    at_ms INTEGER NOT NULL,
    PRIMARY KEY (owner, harness)
);

CREATE TABLE wakes_next (
    id TEXT PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    space TEXT NOT NULL,
    thread TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('message', 'resume', 'ask', 'handoff')),
    message TEXT,
    task TEXT REFERENCES tasks(id),
    ask TEXT REFERENCES asks(id),
    handoff TEXT REFERENCES handoffs(id),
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
INSERT INTO wakes_next(id, agent, space, thread, reason, message, task, ask, due_ms, state, deliveries, retry_ms,
                       deadline_ms, created_ms, claimed_ms)
    SELECT id, agent, space, thread, reason, message, task, ask, due_ms, state, deliveries, retry_ms, deadline_ms,
           created_ms, claimed_ms FROM wakes;
DROP TABLE wakes;
ALTER TABLE wakes_next RENAME TO wakes;
CREATE UNIQUE INDEX wakes_one_per_receipt ON wakes(message, agent) WHERE message IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_reset ON wakes(task, due_ms) WHERE reason = 'resume';
CREATE UNIQUE INDEX wakes_one_per_ask ON wakes(ask) WHERE ask IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_handoff ON wakes(handoff) WHERE handoff IS NOT NULL;
CREATE INDEX wakes_open ON wakes(state, retry_ms) WHERE state IN ('queued', 'handed');
CREATE INDEX wakes_by_agent ON wakes(agent, state);
