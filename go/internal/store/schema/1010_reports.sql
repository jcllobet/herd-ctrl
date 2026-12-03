-- Reports: each owner's report of a decision record, written once and delivered to the owner's agents.
CREATE TABLE reports (
    id TEXT PRIMARY KEY,
    record TEXT NOT NULL REFERENCES decision_records(id),
    owner TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('decision', 'plan', 'amendment', 'result')),
    task TEXT REFERENCES threads(id),
    message TEXT REFERENCES messages(id),
    text TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    UNIQUE (record, owner, kind),
    CHECK ((kind IN ('plan', 'amendment', 'result')) = (task IS NOT NULL))
);
