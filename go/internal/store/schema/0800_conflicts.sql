-- Conflicts: the coordination of agents whose tasks want overlapping regions of a file, and its ladder.
CREATE TABLE coordinations (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    file TEXT NOT NULL,
    region TEXT NOT NULL,
    holder_task TEXT NOT NULL REFERENCES tasks(id),
    holder_agent TEXT NOT NULL REFERENCES agents(id),
    requester_task TEXT NOT NULL REFERENCES tasks(id),
    requester_agent TEXT NOT NULL REFERENCES agents(id),
    parties TEXT NOT NULL DEFAULT '[]',
    phase TEXT NOT NULL CHECK (phase IN ('plans', 'owner_decides', 'debate', 'pareto', 'owners_asked', 'settled')),
    outcome TEXT CHECK (outcome IN ('apart', 'shared_shape', 'owner_call', 'debate_agreed', 'pareto_picked',
                                    'owners_decided', 'owner_call_silent')),
    decider TEXT NOT NULL DEFAULT 'none',
    owner_call TEXT,
    summary TEXT,
    rounds INTEGER NOT NULL DEFAULT 0 CHECK (rounds >= 0),
    max_rounds INTEGER NOT NULL CHECK (max_rounds >= 1),
    argued TEXT NOT NULL DEFAULT '[]',
    plans TEXT NOT NULL DEFAULT '{}',
    humans_asked INTEGER NOT NULL DEFAULT 0 CHECK (humans_asked IN (0, 1)),
    same_task INTEGER NOT NULL DEFAULT 0 CHECK (same_task IN (0, 1)),
    resolutions INTEGER NOT NULL DEFAULT 0 CHECK (resolutions BETWEEN 0 AND 1),
    debate_deadline_ms INTEGER,
    owners_asked_ms INTEGER,
    opened_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((phase = 'settled') = (outcome IS NOT NULL AND resolutions = 1))
);
CREATE INDEX coordinations_by_task ON coordinations(task, opened_ms);
CREATE INDEX coordinations_open ON coordinations(space, file, phase);
