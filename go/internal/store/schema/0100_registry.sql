-- Registry: the last usage each person's harness reported, kept per owner and harness (agents hold presence).
CREATE TABLE usage_accounts (
    owner TEXT NOT NULL,
    harness TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ok', 'low', 'limited')),
    utilization REAL CHECK (utilization IS NULL OR (utilization >= 0 AND utilization <= 1)),
    window TEXT,
    resets_at_ms INTEGER,
    source TEXT NOT NULL,
    at_ms INTEGER NOT NULL,
    PRIMARY KEY (owner, harness)
);
