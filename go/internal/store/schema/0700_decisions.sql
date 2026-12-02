-- Decisions: one per thread at a time, with every act the parties took and the record of what was agreed.
CREATE TABLE decisions (
    id TEXT PRIMARY KEY,
    thread TEXT NOT NULL REFERENCES threads(id),
    question TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('peers', 'debate', 'first_come', 'pareto')),
    mode_set_by TEXT NOT NULL CHECK (mode_set_by IN ('default', 'policy', 'owners', 'parties')),
    controller TEXT REFERENCES agents(id),
    phase TEXT NOT NULL CHECK (phase IN (
        'open', 'context', 'resolving.peers', 'resolving.debate', 'resolving.first_come', 'resolving.pareto',
        'escalated', 'agreed', 'vetoed', 'closed', 'timed_out')),
    per_party_messages INTEGER NOT NULL CHECK (per_party_messages >= 0),
    rounds INTEGER NOT NULL CHECK (rounds >= 0),
    deadline_ms INTEGER NOT NULL,
    quota_used TEXT NOT NULL DEFAULT '{}',
    standing TEXT NOT NULL DEFAULT '[]',
    vetoes INTEGER NOT NULL DEFAULT 0 CHECK (vetoes >= 0),
    mode_changes INTEGER NOT NULL DEFAULT 0 CHECK (mode_changes BETWEEN 0 AND 1),
    escalated_ms INTEGER,
    state TEXT NOT NULL DEFAULT '{}',
    opened_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK (phase NOT LIKE 'resolving.%' OR substr(phase, 11) = mode)
);
CREATE INDEX decisions_by_thread ON decisions(thread, opened_ms);
CREATE INDEX decisions_due ON decisions(deadline_ms) WHERE phase NOT IN ('closed', 'timed_out');

CREATE TABLE decision_acts (
    id TEXT PRIMARY KEY,
    decision TEXT NOT NULL REFERENCES decisions(id),
    actor TEXT NOT NULL,
    act TEXT NOT NULL,
    body TEXT NOT NULL,
    at_ms INTEGER NOT NULL
);
CREATE INDEX decision_acts_by_decision ON decision_acts(decision, at_ms);

CREATE TABLE decision_records (
    id TEXT PRIMARY KEY,
    decision TEXT NOT NULL UNIQUE REFERENCES decisions(id),
    decided_by TEXT NOT NULL CHECK (decided_by IN ('parties', 'controller', 'owners', 'rule')),
    provisional INTEGER NOT NULL CHECK (provisional IN (0, 1)),
    plan TEXT NOT NULL,
    steps_done TEXT NOT NULL DEFAULT '[]',
    at_ms INTEGER NOT NULL
);
