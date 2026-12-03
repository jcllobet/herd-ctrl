-- Watcher: each offer of a paused task to another agent, the notices its owner gets once per pause, and the
-- takeovers that run on a teammate's usage.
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
CREATE INDEX handoffs_by_agent ON handoffs(agent, state);

CREATE TABLE handoff_notices (
    task TEXT NOT NULL REFERENCES tasks(id),
    pause INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('nobody', 'hops')),
    owner TEXT NOT NULL,
    told_ms INTEGER NOT NULL,
    PRIMARY KEY (task, pause, kind)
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
