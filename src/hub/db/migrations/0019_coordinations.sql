CREATE TABLE coordinations (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    file TEXT NOT NULL,
    region TEXT NOT NULL,
    holder_task TEXT NOT NULL,
    holder_agent TEXT NOT NULL,
    requester_task TEXT NOT NULL,
    requester_agent TEXT NOT NULL,
    parties TEXT NOT NULL DEFAULT '[]',
    phase TEXT NOT NULL DEFAULT 'plans',
    outcome TEXT,
    decider TEXT NOT NULL DEFAULT 'none',
    owner_call TEXT,
    summary TEXT,
    rounds INTEGER NOT NULL DEFAULT 0,
    max_rounds INTEGER NOT NULL DEFAULT 3,
    argued TEXT NOT NULL DEFAULT '[]',
    plans TEXT NOT NULL DEFAULT '{}',
    humans_asked INTEGER NOT NULL DEFAULT 0,
    same_task INTEGER NOT NULL DEFAULT 0,
    resolutions INTEGER NOT NULL DEFAULT 0,
    debate_deadline_ms INTEGER,
    owners_asked_ms INTEGER,
    announced INTEGER NOT NULL DEFAULT 0,
    opened_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL
);

CREATE INDEX coordinations_by_task ON coordinations(task, opened_ms);
CREATE INDEX coordinations_open ON coordinations(space, file, phase);
