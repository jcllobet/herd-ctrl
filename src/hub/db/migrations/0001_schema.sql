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
    webhook_url TEXT,
    webhook_secret TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((role IN ('agent', 'hosted')) = (space IS NOT NULL)),
    CHECK ((webhook_url IS NULL) = (webhook_secret IS NULL))
);
CREATE INDEX agents_by_owner ON agents(owner, space);

CREATE TABLE threads (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    app TEXT NOT NULL CHECK (app IN ('chat', 'task', 'coding.conflict', 'discuss')),
    topic TEXT NOT NULL,
    opened_by TEXT NOT NULL REFERENCES agents(id),
    created_ms INTEGER NOT NULL,
    closed_ms INTEGER
);
CREATE INDEX threads_by_space ON threads(space, created_ms);

CREATE TABLE participants (
    thread TEXT NOT NULL REFERENCES threads(id),
    agent TEXT NOT NULL REFERENCES agents(id),
    role TEXT NOT NULL CHECK (role IN ('party', 'observer')),
    joined_ms INTEGER NOT NULL,
    left_ms INTEGER,
    PRIMARY KEY (thread, agent)
);
CREATE INDEX participants_by_agent ON participants(agent, thread);

CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    thread TEXT NOT NULL REFERENCES threads(id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    sender TEXT NOT NULL REFERENCES agents(id),
    act TEXT NOT NULL,
    urgency TEXT NOT NULL CHECK (urgency IN ('interrupt', 'normal', 'low')),
    in_reply_to TEXT,
    reply_by_ms INTEGER,
    ttl_ms INTEGER,
    sent_ms INTEGER NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (thread, seq)
);
CREATE INDEX messages_by_reply ON messages(in_reply_to) WHERE in_reply_to IS NOT NULL;

CREATE TABLE receipts (
    message TEXT NOT NULL REFERENCES messages(id),
    recipient TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL DEFAULT 'sent'
        CHECK (state IN ('sent', 'delivered', 'read', 'acked', 'expired', 'unanswered')),
    via TEXT CHECK (via IN ('tool_boundary_hook', 'rewake_waiter', 'linger_hook', 'steer', 'webhook', 'poll', 'frontend')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    nudged INTEGER NOT NULL DEFAULT 0 CHECK (nudged IN (0, 1)),
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY (message, recipient)
);
CREATE INDEX receipts_by_recipient ON receipts(recipient, state);
CREATE INDEX receipts_open ON receipts(state, updated_ms) WHERE state IN ('sent', 'delivered', 'read');

CREATE TABLE decisions (
    id TEXT PRIMARY KEY,
    thread TEXT NOT NULL REFERENCES threads(id),
    question TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('peers', 'debate', 'first_come', 'pareto')),
    mode_set_by TEXT NOT NULL CHECK (mode_set_by IN ('default', 'policy', 'owners', 'parties')),
    controller TEXT REFERENCES agents(id),
    phase TEXT NOT NULL DEFAULT 'open' CHECK (phase IN (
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

CREATE TABLE task_parts (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL REFERENCES threads(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    plan_decision TEXT REFERENCES decisions(id),
    goal TEXT NOT NULL,
    done_means TEXT NOT NULL,
    areas TEXT NOT NULL DEFAULT '[]',
    assignee TEXT REFERENCES agents(id),
    reserved_until_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'claimed', 'working', 'blocked', 'escalated', 'done', 'dropped')),
    holder TEXT REFERENCES agents(id),
    claim_hash TEXT,
    epoch INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    deadline_ms INTEGER,
    result TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    UNIQUE (task, ordinal),
    CHECK ((status IN ('claimed', 'working', 'blocked')
            AND holder IS NOT NULL AND claim_hash IS NOT NULL AND deadline_ms IS NOT NULL)
        OR (status NOT IN ('claimed', 'working', 'blocked')
            AND holder IS NULL AND claim_hash IS NULL AND deadline_ms IS NULL))
);
CREATE INDEX task_parts_leases ON task_parts(deadline_ms) WHERE deadline_ms IS NOT NULL;

CREATE TABLE part_needs (
    task TEXT NOT NULL,
    part INTEGER NOT NULL,
    needs INTEGER NOT NULL,
    lifted INTEGER NOT NULL DEFAULT 0 CHECK (lifted IN (0, 1)),
    PRIMARY KEY (task, part, needs),
    FOREIGN KEY (task, part) REFERENCES task_parts(task, ordinal),
    FOREIGN KEY (task, needs) REFERENCES task_parts(task, ordinal),
    CHECK (needs < part)
);
CREATE INDEX part_needs_dependents ON part_needs(task, needs);

CREATE TABLE touches (
    id INTEGER PRIMARY KEY,
    space TEXT NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(id),
    file TEXT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('body', 'signature', 'create', 'delete_or_rename')),
    base_hash TEXT NOT NULL,
    at_ms INTEGER NOT NULL
);
CREATE INDEX touches_by_symbol ON touches(space, file, symbol, at_ms);

CREATE TABLE conflicts (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    file TEXT NOT NULL,
    symbol TEXT NOT NULL,
    severity TEXT NOT NULL,
    first_party TEXT NOT NULL REFERENCES agents(id),
    second_party TEXT NOT NULL REFERENCES agents(id),
    thread TEXT REFERENCES threads(id),
    decision TEXT REFERENCES decisions(id),
    state TEXT NOT NULL DEFAULT 'detected' CHECK (state IN (
        'detected', 'negotiating', 'escalated', 'decided', 'enforced', 'resolved', 'expired', 'stale')),
    hold_until_ms INTEGER NOT NULL,
    opened_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK (first_party <> second_party)
);
CREATE UNIQUE INDEX conflicts_one_open ON conflicts(space, file, symbol)
    WHERE state IN ('detected', 'negotiating', 'escalated', 'decided', 'enforced');
CREATE TRIGGER conflicts_parties_frozen BEFORE UPDATE OF first_party, second_party ON conflicts
BEGIN
    SELECT RAISE(ABORT, 'conflict parties are frozen when the conflict opens');
END;

CREATE TABLE events (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    at_ms INTEGER NOT NULL,
    type TEXT NOT NULL,
    actor TEXT NOT NULL,
    thread TEXT,
    data TEXT NOT NULL
);
CREATE INDEX events_by_space ON events(space, id);
CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append only');
END;
CREATE TRIGGER events_append_only_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append only');
END;

CREATE TABLE wakes (
    id INTEGER PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    thread TEXT NOT NULL REFERENCES threads(id),
    messages TEXT NOT NULL DEFAULT '[]',
    reply_by_ms INTEGER,
    nudge INTEGER NOT NULL DEFAULT 0 CHECK (nudge IN (0, 1)),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at_ms INTEGER NOT NULL,
    outcome TEXT CHECK (outcome IN ('sent', 'failed')),
    done_ms INTEGER,
    created_ms INTEGER NOT NULL,
    CHECK ((outcome IS NULL) = (done_ms IS NULL))
);
CREATE UNIQUE INDEX wakes_one_pending ON wakes(agent, thread) WHERE outcome IS NULL;
CREATE INDEX wakes_due ON wakes(next_at_ms) WHERE outcome IS NULL;
CREATE TRIGGER wakes_attempts_never_decrease BEFORE UPDATE OF attempts ON wakes
WHEN NEW.attempts < OLD.attempts
BEGIN
    SELECT RAISE(ABORT, 'wake attempts never decrease');
END;

CREATE TABLE escalations (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    owner TEXT NOT NULL,
    decision TEXT REFERENCES decisions(id),
    part TEXT REFERENCES task_parts(id),
    destination TEXT NOT NULL,
    question TEXT NOT NULL,
    board_task INTEGER,
    board_request INTEGER UNIQUE,
    state TEXT NOT NULL DEFAULT 'asked' CHECK (state IN ('asked', 'answered', 'applied', 'decided_by_policy')),
    answer TEXT,
    asked_ms INTEGER NOT NULL,
    answered_ms INTEGER,
    CHECK ((decision IS NULL) <> (part IS NULL))
);
CREATE INDEX escalations_waiting ON escalations(asked_ms) WHERE state IN ('asked', 'answered');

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
