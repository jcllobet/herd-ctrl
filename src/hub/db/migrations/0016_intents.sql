DROP TABLE conflicts;
DROP TABLE touches;

CREATE TABLE intents (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    file TEXT NOT NULL,
    region TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    holder TEXT NOT NULL REFERENCES agents(id),
    note TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('held', 'parked', 'released', 'freed')),
    landed_commit TEXT,
    since_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((state = 'released') = (landed_commit IS NOT NULL))
);
CREATE UNIQUE INDEX intents_one_live ON intents(space, file, region) WHERE state IN ('held', 'parked');
CREATE INDEX intents_by_task ON intents(task, state);
CREATE INDEX intents_live_files ON intents(space, file) WHERE state IN ('held', 'parked');
CREATE INDEX intents_landed ON intents(space, file, updated_ms) WHERE state = 'released';

CREATE TABLE intent_labels (
    task TEXT PRIMARY KEY REFERENCES tasks(id),
    value TEXT NOT NULL
);
