PRAGMA defer_foreign_keys = ON;

CREATE TABLE channels (
    space TEXT PRIMARY KEY,
    channel TEXT NOT NULL UNIQUE,
    bound_ms INTEGER NOT NULL,
    backfilled_ms INTEGER
);

CREATE TABLE hub_secret (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    secret TEXT NOT NULL
);
INSERT INTO hub_secret(id, secret) VALUES (1, lower(hex(randomblob(32))));

CREATE TABLE tasks_next (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    board_task TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ready', 'working', 'checkin', 'blocked', 'paused', 'offered', 'taken',
                                         'completed', 'failed', 'canceled')),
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

CREATE TRIGGER tool_claims_end_with_the_claim AFTER UPDATE OF controller ON tasks
WHEN NEW.controller IS NOT OLD.controller
BEGIN
    DELETE FROM tool_claims WHERE task = NEW.id;
END;

DROP TRIGGER events_append_only_update;
CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events
WHEN NEW.id IS NOT OLD.id OR NEW.space IS NOT OLD.space OR NEW.at_ms IS NOT OLD.at_ms OR NEW.type IS NOT OLD.type
    OR NEW.actor IS NOT OLD.actor OR NEW.thread IS NOT OLD.thread
    OR json_remove(NEW.data, '$.text', '$.topic', '$.title') IS NOT json_remove(OLD.data, '$.text', '$.topic', '$.title')
BEGIN
    SELECT RAISE(ABORT, 'events are append only, but for text its Board author changed');
END;
