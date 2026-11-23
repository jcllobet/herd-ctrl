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
                                                'stopped', 'stalled', 'member_removed', 'access_lost')),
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
    CHECK ((state IN ('working', 'checkin')) = (controller IS NOT NULL)),
    CHECK ((state IN ('paused', 'offered')) = (paused_by IS NOT NULL AND paused_reason IS NOT NULL))
);
INSERT INTO tasks_next SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_next RENAME TO tasks;
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');

CREATE TRIGGER tool_claims_end_with_the_claim AFTER UPDATE OF controller ON tasks
WHEN NEW.controller IS NOT OLD.controller
BEGIN
    DELETE FROM tool_claims WHERE task = NEW.id;
END;

CREATE TABLE suggestions (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('task', 'thread')),
    by TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'accepted', 'declined', 'withdrawn')),
    decided_by TEXT,
    reason TEXT,
    text TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL
);
CREATE INDEX suggestions_by_space ON suggestions(space, state);
CREATE INDEX suggestions_by_submitter ON suggestions(by);

CREATE TABLE moved_cards (
    card TEXT PRIMARY KEY,
    task TEXT NOT NULL REFERENCES tasks(id),
    moved_to TEXT NOT NULL,
    moved_ms INTEGER NOT NULL
);
