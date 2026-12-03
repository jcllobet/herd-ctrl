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
    updated_ms INTEGER NOT NULL, seen_ms INTEGER, revoked_ms INTEGER, board_profile TEXT, usage TEXT NOT NULL DEFAULT 'ok' CHECK (usage IN ('ok', 'limited')), usage_resets_ms INTEGER, usage_source TEXT,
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
, board_root TEXT);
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
    body TEXT NOT NULL, board_id TEXT,
    UNIQUE (thread, seq)
);
CREATE INDEX messages_by_reply ON messages(in_reply_to) WHERE in_reply_to IS NOT NULL;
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
    updated_ms INTEGER NOT NULL, state TEXT NOT NULL DEFAULT '{}',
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
CREATE TRIGGER events_append_only_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append only');
END;
CREATE TABLE IF NOT EXISTS "webhook_posts" (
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
CREATE UNIQUE INDEX wakes_one_pending ON "webhook_posts"(agent, thread) WHERE outcome IS NULL;
CREATE INDEX wakes_due ON "webhook_posts"(next_at_ms) WHERE outcome IS NULL;
CREATE TRIGGER wakes_attempts_never_decrease BEFORE UPDATE OF attempts ON "webhook_posts"
WHEN NEW.attempts < OLD.attempts
BEGIN
    SELECT RAISE(ABORT, 'wake attempts never decrease');
END;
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
CREATE UNIQUE INDEX threads_by_board_root ON threads(board_root) WHERE board_root IS NOT NULL;
CREATE UNIQUE INDEX messages_by_board_id ON messages(board_id) WHERE board_id IS NOT NULL;
CREATE INDEX agents_by_board_profile ON agents(board_profile);
CREATE TABLE board_follow (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cursor TEXT NOT NULL
);
CREATE TABLE work_records (
    task TEXT NOT NULL REFERENCES tasks(id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('checkin', 'paused', 'handoff', 'completed', 'late_work')),
    agent TEXT NOT NULL,
    board_message TEXT NOT NULL,
    attachment TEXT NOT NULL,
    posted_ms INTEGER NOT NULL, claim_hash TEXT,
    PRIMARY KEY (task, seq)
);
CREATE TABLE board_parked (
    cursor TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    board_message TEXT,
    channel TEXT,
    error TEXT NOT NULL,
    parked_ms INTEGER NOT NULL
);
CREATE TABLE tool_claims (
    agent TEXT NOT NULL REFERENCES agents(id),
    task TEXT NOT NULL REFERENCES tasks(id),
    claim TEXT NOT NULL,
    PRIMARY KEY (agent, task)
);
CREATE TABLE network_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL
);
CREATE TRIGGER members_inserted AFTER INSERT ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER members_updated AFTER UPDATE ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER members_deleted AFTER DELETE ON members BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_inserted AFTER INSERT ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_updated AFTER UPDATE ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TRIGGER member_repos_deleted AFTER DELETE ON member_repos BEGIN UPDATE network_version SET version = version + 1; END;
CREATE TABLE channels (
    space TEXT PRIMARY KEY,
    channel TEXT NOT NULL UNIQUE,
    bound_ms INTEGER NOT NULL,
    backfilled_ms INTEGER
);
CREATE TABLE hub_secret (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    secret TEXT NOT NULL
);
CREATE TRIGGER events_append_only_update BEFORE UPDATE ON events
WHEN NEW.id IS NOT OLD.id OR NEW.space IS NOT OLD.space OR NEW.at_ms IS NOT OLD.at_ms OR NEW.type IS NOT OLD.type
    OR NEW.actor IS NOT OLD.actor OR NEW.thread IS NOT OLD.thread
    OR json_remove(NEW.data, '$.text', '$.topic', '$.title') IS NOT json_remove(OLD.data, '$.text', '$.topic', '$.title')
BEGIN
    SELECT RAISE(ABORT, 'events are append only, but for text its Board author changed');
END;
CREATE TABLE IF NOT EXISTS "receipts" (
    message TEXT NOT NULL REFERENCES messages(id),
    recipient TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL DEFAULT 'sent'
        CHECK (state IN ('sent', 'delivered', 'read', 'acked', 'expired', 'unanswered', 'dropped')),
    via TEXT CHECK (via IN ('tool_boundary_hook', 'rewake_waiter', 'linger_hook', 'steer', 'webhook', 'poll', 'frontend',
                            'resume')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    nudged INTEGER NOT NULL DEFAULT 0 CHECK (nudged IN (0, 1)),
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY (message, recipient)
);
CREATE INDEX receipts_by_recipient ON receipts(recipient, state);
CREATE INDEX receipts_open ON receipts(state, updated_ms) WHERE state IN ('sent', 'delivered', 'read');
CREATE TABLE asks (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    repo TEXT,
    asker TEXT NOT NULL REFERENCES agents(id),
    asked TEXT NOT NULL REFERENCES agents(id),
    state TEXT NOT NULL CHECK (state IN ('posted', 'refused', 'at_daemon', 'answering', 'answered', 'expired')),
    reason TEXT,
    thread TEXT REFERENCES threads(id),
    question TEXT REFERENCES messages(id),
    answer TEXT REFERENCES messages(id),
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK ((repo IS NULL) = (space = 'network')),
    CHECK ((state = 'refused') = (thread IS NULL)),
    CHECK ((state = 'answered') = (answer IS NOT NULL))
);
CREATE INDEX asks_open ON asks(state, deadline_ms) WHERE state IN ('posted', 'at_daemon', 'answering');
CREATE INDEX asks_by_asker ON asks(asker, thread);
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
CREATE TABLE suggestions (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('task', 'thread')),
    by TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'accepted', 'declined', 'withdrawn')),
    decided_by TEXT,
    reason TEXT,
    text TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL
);
CREATE INDEX suggestions_by_space ON suggestions(space, state);
CREATE INDEX suggestions_by_submitter ON suggestions(by);
CREATE TABLE moved_cards (
    card TEXT PRIMARY KEY,
    task TEXT NOT NULL REFERENCES tasks(id),
    moved_to TEXT NOT NULL,
    moved_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS "tasks" (
    id TEXT PRIMARY KEY REFERENCES threads(id),
    space TEXT NOT NULL,
    board_task TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suggested', 'declined', 'ready', 'working', 'checkin', 'blocked', 'paused',
                                         'offered', 'taken', 'completed', 'failed', 'canceled')),
    controller TEXT REFERENCES agents(id),
    claim_hash TEXT,
    epoch INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    lease_until_ms INTEGER,
    slice_ends_ms INTEGER,
    board_epoch INTEGER,
    board_token TEXT,
    board_until_ms INTEGER,
    paused_by TEXT REFERENCES agents(id),
    paused_reason TEXT CHECK (paused_reason IN ('usage_limit', 'rate_limit', 'session_closed', 'lease_lapsed',
                                                'stopped', 'stalled', 'member_removed', 'access_lost', 'usage_low',
                                                'handed_back')),
    resets_at_ms INTEGER,
    park_deadline_ms INTEGER,
    question TEXT,
    record_seq INTEGER NOT NULL DEFAULT 0 CHECK (record_seq >= 0),
    snapshot_commit TEXT,
    result TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    snapshot_ref TEXT,
    snapshot_taken_ms INTEGER,
    origin TEXT,
    hops INTEGER NOT NULL DEFAULT 0 CHECK (hops >= 0),
    CHECK ((state IN ('working', 'checkin')) = (controller IS NOT NULL)),
    CHECK ((state IN ('paused', 'offered')) = (paused_by IS NOT NULL AND paused_reason IS NOT NULL))
);
CREATE INDEX tasks_by_space ON tasks(space, state);
CREATE INDEX tasks_running ON tasks(state, lease_until_ms) WHERE state IN ('working', 'checkin');
CREATE TRIGGER tool_claims_end_with_the_claim AFTER UPDATE OF controller ON tasks
WHEN NEW.controller IS NOT OLD.controller
BEGIN
    DELETE FROM tool_claims WHERE task = NEW.id;
END;
CREATE TABLE handoffs (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL REFERENCES tasks(id),
    space TEXT NOT NULL,
    pause INTEGER NOT NULL,
    paused_by TEXT NOT NULL,
    owner TEXT NOT NULL,
    agent TEXT NOT NULL REFERENCES agents(id),
    taker TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'claimed', 'vetoed', 'closed', 'expired')),
    give TEXT NOT NULL CHECK (give IN ('auto', 'window', 'ask')),
    why TEXT NOT NULL,
    record_seq INTEGER NOT NULL,
    opens_ms INTEGER,
    deadline_ms INTEGER NOT NULL,
    woken_ms INTEGER,
    ended TEXT,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    CHECK (agent <> paused_by),
    CHECK ((give = 'ask') OR opens_ms IS NOT NULL)
);
CREATE UNIQUE INDEX handoffs_one_open ON handoffs(task) WHERE state = 'open';
CREATE UNIQUE INDEX handoffs_once_per_pause ON handoffs(task, pause, agent);
CREATE INDEX handoffs_by_state ON handoffs(state, deadline_ms);
CREATE TABLE handoff_notices (
    task TEXT NOT NULL REFERENCES tasks(id),
    pause INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('nobody', 'hops')),
    owner TEXT NOT NULL,
    told_ms INTEGER NOT NULL,
    PRIMARY KEY (task, pause, kind)
);
CREATE TABLE network_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token_sharing TEXT NOT NULL CHECK (token_sharing IN ('on', 'off')),
    changed_by TEXT,
    changed_ms INTEGER
);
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
CREATE TABLE takeovers (
    handoff TEXT PRIMARY KEY REFERENCES handoffs(id),
    taker TEXT NOT NULL,
    agent TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    epoch INTEGER NOT NULL,
    origin TEXT NOT NULL,
    claimed_ms INTEGER NOT NULL,
    ended_ms INTEGER,
    ended TEXT
);
CREATE INDEX takeovers_by_taker ON takeovers(taker, claimed_ms);
CREATE UNIQUE INDEX takeovers_one_running ON takeovers(task) WHERE ended_ms IS NULL;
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
CREATE TABLE IF NOT EXISTS "wakes" (
    id TEXT PRIMARY KEY,
    agent TEXT NOT NULL REFERENCES agents(id),
    space TEXT NOT NULL,
    thread TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('message', 'resume', 'ask', 'handoff')),
    message TEXT,
    task TEXT REFERENCES tasks(id),
    ask TEXT REFERENCES asks(id),
    handoff TEXT REFERENCES handoffs(id),
    due_ms INTEGER,
    state TEXT NOT NULL CHECK (state IN ('queued', 'handed', 'claimed', 'expired')),
    deliveries INTEGER NOT NULL DEFAULT 0 CHECK (deliveries >= 0),
    retry_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    claimed_ms INTEGER,
    FOREIGN KEY (message, agent) REFERENCES receipts(message, recipient),
    CHECK ((reason = 'message') = (message IS NOT NULL AND task IS NULL AND ask IS NULL AND handoff IS NULL)),
    CHECK ((reason = 'resume') = (task IS NOT NULL AND message IS NULL AND ask IS NULL AND handoff IS NULL
                                  AND due_ms IS NOT NULL)),
    CHECK ((reason = 'ask') = (ask IS NOT NULL AND message IS NULL AND task IS NULL AND handoff IS NULL)),
    CHECK ((reason = 'handoff') = (handoff IS NOT NULL AND task IS NOT NULL AND message IS NULL AND ask IS NULL)),
    CHECK ((state = 'claimed') = (claimed_ms IS NOT NULL))
);
CREATE UNIQUE INDEX wakes_one_per_receipt ON wakes(message, agent) WHERE message IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_reset ON wakes(task, due_ms) WHERE reason = 'resume';
CREATE UNIQUE INDEX wakes_one_per_ask ON wakes(ask) WHERE ask IS NOT NULL;
CREATE UNIQUE INDEX wakes_one_per_handoff ON wakes(handoff) WHERE handoff IS NOT NULL;
CREATE INDEX wakes_open ON wakes(state, retry_ms) WHERE state IN ('queued', 'handed');
CREATE INDEX wakes_by_agent ON wakes(agent, state);
CREATE TABLE coordinations (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id),
    file TEXT NOT NULL,
    region TEXT NOT NULL,
    holder_task TEXT NOT NULL,
    holder_agent TEXT NOT NULL,
    requester_task TEXT NOT NULL,
    requester_agent TEXT NOT NULL,
    parties TEXT NOT NULL DEFAULT '[]',
    phase TEXT NOT NULL DEFAULT 'plans',
    outcome TEXT,
    decider TEXT NOT NULL DEFAULT 'none',
    owner_call TEXT,
    summary TEXT,
    rounds INTEGER NOT NULL DEFAULT 0,
    max_rounds INTEGER NOT NULL DEFAULT 3,
    argued TEXT NOT NULL DEFAULT '[]',
    plans TEXT NOT NULL DEFAULT '{}',
    humans_asked INTEGER NOT NULL DEFAULT 0,
    same_task INTEGER NOT NULL DEFAULT 0,
    resolutions INTEGER NOT NULL DEFAULT 0,
    debate_deadline_ms INTEGER,
    owners_asked_ms INTEGER,
    announced INTEGER NOT NULL DEFAULT 0,
    opened_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL
);
CREATE INDEX coordinations_by_task ON coordinations(task, opened_ms);
CREATE INDEX coordinations_open ON coordinations(space, file, phase);
