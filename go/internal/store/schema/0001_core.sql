-- Core: identities and tokens, the network's members, and the event log. Every route reads these.
CREATE TABLE agents (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    space TEXT,
    role TEXT NOT NULL CHECK (role IN ('owner', 'agent', 'hosted', 'frontend')),
    card TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    presence TEXT NOT NULL DEFAULT 'offline'
        CHECK (presence IN ('offline', 'idle', 'asleep', 'busy_interruptible', 'busy_uninterruptible')),
    presence_ms INTEGER,
    seen_ms INTEGER,
    usage TEXT NOT NULL DEFAULT 'ok' CHECK (usage IN ('ok', 'low', 'limited')),
    usage_resets_ms INTEGER,
    usage_source TEXT,
    webhook_url TEXT,
    webhook_secret TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    revoked_ms INTEGER,
    CHECK ((role IN ('agent', 'hosted')) = (space IS NOT NULL)),
    CHECK ((webhook_url IS NULL) = (webhook_secret IS NULL))
);
CREATE INDEX agents_by_space ON agents(space, owner);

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

CREATE TABLE network_version (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
INSERT INTO network_version(id, version) VALUES (1, 0);

CREATE TABLE hub_secret (id INTEGER PRIMARY KEY CHECK (id = 1), secret TEXT NOT NULL);

CREATE TABLE events (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    at_ms INTEGER NOT NULL,
    type TEXT NOT NULL,
    actor TEXT NOT NULL,
    thread TEXT,
    data TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX events_by_space ON events(space, id);
