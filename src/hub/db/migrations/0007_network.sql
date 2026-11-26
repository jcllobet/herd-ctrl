CREATE TABLE members (
    login TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('invited', 'member', 'removed')),
    invited_by TEXT,
    expires_ms INTEGER,
    since_ms INTEGER,
    updated_ms INTEGER NOT NULL,
    CHECK ((state = 'invited') = (expires_ms IS NOT NULL)),
    CHECK ((state = 'member') = (since_ms IS NOT NULL))
);

CREATE TABLE member_repos (
    login TEXT NOT NULL REFERENCES members(login),
    repo TEXT NOT NULL,
    PRIMARY KEY (login, repo)
) WITHOUT ROWID;

INSERT INTO members(login, state, since_ms, updated_ms)
    SELECT DISTINCT owner, 'member', 0, 0 FROM agents WHERE role = 'owner' AND owner <> 'hub';
INSERT INTO member_repos(login, repo) SELECT login, '*' FROM members;

ALTER TABLE agents ADD COLUMN revoked_ms INTEGER;

CREATE TABLE receipts_next (
    message TEXT NOT NULL REFERENCES messages(id),
    recipient TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL DEFAULT 'sent'
        CHECK (state IN ('sent', 'delivered', 'read', 'acked', 'expired', 'unanswered', 'dropped')),
    via TEXT CHECK (via IN ('tool_boundary_hook', 'rewake_waiter', 'linger_hook', 'steer', 'webhook', 'poll', 'frontend')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    nudged INTEGER NOT NULL DEFAULT 0 CHECK (nudged IN (0, 1)),
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY (message, recipient)
);
INSERT INTO receipts_next SELECT message, recipient, state, via, attempts, nudged, updated_ms FROM receipts;
DROP TABLE receipts;
ALTER TABLE receipts_next RENAME TO receipts;
CREATE INDEX receipts_by_recipient ON receipts(recipient, state);
CREATE INDEX receipts_open ON receipts(state, updated_ms) WHERE state IN ('sent', 'delivered', 'read');
