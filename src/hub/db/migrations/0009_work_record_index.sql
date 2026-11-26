CREATE TABLE tasks_next (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    board_task TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ready', 'working', 'checkin', 'blocked', 'paused', 'offered', 'completed')),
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
                                                'stopped', 'stalled', 'member_removed', 'access_lost')),
    resets_at_ms INTEGER,
    park_deadline_ms INTEGER,
    question TEXT,
    record_seq INTEGER NOT NULL DEFAULT 0 CHECK (record_seq >= 0),
    snapshot_commit TEXT,
    result TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((state IN ('working', 'checkin')) = (controller IS NOT NULL)),
    CHECK ((state IN ('paused', 'offered')) = (paused_by IS NOT NULL AND paused_reason IS NOT NULL))
);
INSERT INTO tasks_next SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_next RENAME TO tasks;
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');

CREATE TABLE work_records (
    task TEXT NOT NULL REFERENCES tasks(id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('checkin', 'paused', 'handoff', 'completed', 'late_work')),
    agent TEXT NOT NULL,
    board_message TEXT NOT NULL,
    attachment TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    posted_ms INTEGER NOT NULL,
    PRIMARY KEY (task, seq)
);

CREATE TABLE board_parked (
    cursor TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    board_message TEXT,
    channel TEXT,
    error TEXT NOT NULL,
    parked_ms INTEGER NOT NULL
);

CREATE TABLE tool_claims (
    agent TEXT NOT NULL REFERENCES agents(id),
    task TEXT NOT NULL REFERENCES tasks(id),
    claim TEXT NOT NULL,
    PRIMARY KEY (agent, task)
);
