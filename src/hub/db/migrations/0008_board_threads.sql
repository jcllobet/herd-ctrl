DROP TABLE board_handovers;
DROP TABLE board_intake;
DROP TABLE board_links;
DROP TABLE board_cursor;
DROP TABLE escalations;
DROP TABLE part_needs;
DROP TABLE task_parts;

ALTER TABLE threads ADD COLUMN board_root TEXT;
CREATE UNIQUE INDEX threads_by_board_root ON threads(board_root) WHERE board_root IS NOT NULL;

ALTER TABLE messages ADD COLUMN board_id TEXT;
CREATE UNIQUE INDEX messages_by_board_id ON messages(board_id) WHERE board_id IS NOT NULL;

ALTER TABLE agents ADD COLUMN board_profile TEXT;
CREATE INDEX agents_by_board_profile ON agents(board_profile);

CREATE TABLE board_follow (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cursor TEXT NOT NULL
);

CREATE TABLE tasks (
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
                                                'stopped', 'stalled', 'member_removed')),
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
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');
