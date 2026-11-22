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
