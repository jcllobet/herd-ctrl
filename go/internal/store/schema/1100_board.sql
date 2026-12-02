-- Board bridge: which Board message mirrors which hub thread, message, task or record, the claim the bridge holds
-- on each task card, and how far it has read each event log. Only internal/bridge/board writes these.
CREATE TABLE board_links (
    hub_id TEXT PRIMARY KEY,
    board_id TEXT NOT NULL UNIQUE
) WITHOUT ROWID;

CREATE TABLE board_channels (
    channel TEXT PRIMARY KEY,
    space TEXT NOT NULL UNIQUE
) WITHOUT ROWID;

CREATE TABLE board_claims (
    card TEXT PRIMARY KEY,
    epoch INTEGER NOT NULL,
    token TEXT NOT NULL,
    until_ms INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE board_cursors (
    log TEXT PRIMARY KEY CHECK (log IN ('hub', 'board')),
    cursor TEXT NOT NULL
) WITHOUT ROWID;
