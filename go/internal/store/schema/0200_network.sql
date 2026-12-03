-- Network: whether members lend each other usage, and each person's terms for handing work over.
CREATE TABLE network_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token_sharing TEXT NOT NULL CHECK (token_sharing IN ('on', 'off')),
    changed_by TEXT,
    changed_ms INTEGER
);
INSERT INTO network_settings(id, token_sharing) VALUES (1, 'off');

CREATE TABLE sharing (
    login TEXT PRIMARY KEY,
    take TEXT NOT NULL CHECK (take IN ('on', 'off')),
    give TEXT NOT NULL CHECK (give IN ('auto', 'window', 'ask', 'never')),
    window_s INTEGER NOT NULL CHECK (window_s BETWEEN 0 AND 86400),
    repos TEXT NOT NULL,
    at_once INTEGER NOT NULL CHECK (at_once BETWEEN 0 AND 20),
    daily INTEGER NOT NULL CHECK (daily BETWEEN 0 AND 100),
    reserve REAL NOT NULL CHECK (reserve >= 0 AND reserve <= 1),
    quiet_hours TEXT,
    sessions TEXT NOT NULL CHECK (sessions IN ('on', 'off')),
    updated_ms INTEGER NOT NULL
);
