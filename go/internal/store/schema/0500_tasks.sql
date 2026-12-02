-- Tasks: the hub holds each task's claim, epoch and lease itself, its work records whole, and the suggestions
-- members who cannot read a repository make to it.
CREATE TABLE tasks (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'declined', 'ready', 'working', 'checkin', 'blocked', 'paused',
                                         'offered', 'completed', 'canceled')),
    controller TEXT REFERENCES agents(id),
    claim_hash TEXT,
    epoch INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    lease_until_ms INTEGER,
    slice_ends_ms INTEGER,
    paused_by TEXT REFERENCES agents(id),
    paused_reason TEXT CHECK (paused_reason IN ('usage_limit', 'rate_limit', 'session_closed', 'lease_lapsed',
                                                'stopped', 'stalled', 'member_removed', 'access_lost', 'usage_low',
                                                'handed_back')),
    resets_at_ms INTEGER,
    park_deadline_ms INTEGER,
    question TEXT,
    record_seq INTEGER NOT NULL DEFAULT 0 CHECK (record_seq >= 0),
    snapshot_commit TEXT,
    snapshot_ref TEXT,
    snapshot_taken_ms INTEGER,
    result TEXT,
    origin TEXT,
    hops INTEGER NOT NULL DEFAULT 0 CHECK (hops >= 0),
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((state IN ('working', 'checkin')) = (controller IS NOT NULL)),
    CHECK ((state IN ('paused', 'offered')) = (paused_by IS NOT NULL AND paused_reason IS NOT NULL))
);
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');
CREATE INDEX tasks_parked ON tasks(state, park_deadline_ms) WHERE state IN ('paused', 'offered');

CREATE TABLE work_records (
    task TEXT NOT NULL REFERENCES tasks(id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('checkin', 'paused', 'handoff', 'completed', 'late_work')),
    agent TEXT NOT NULL REFERENCES agents(id),
    body TEXT NOT NULL,
    claim_hash TEXT,
    posted_ms INTEGER NOT NULL,
    PRIMARY KEY (task, seq)
) WITHOUT ROWID;
CREATE INDEX work_records_by_claim ON work_records(task, claim_hash);

CREATE TABLE suggestions (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('task', 'thread')),
    by TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'accepted', 'declined', 'withdrawn')),
    decided_by TEXT,
    reason TEXT,
    text TEXT NOT NULL,
    names TEXT NOT NULL DEFAULT '[]',
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL
);
CREATE INDEX suggestions_by_space ON suggestions(space, state);
CREATE INDEX suggestions_by_submitter ON suggestions(by);
