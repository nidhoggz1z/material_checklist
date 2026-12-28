CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at INTEGER NOT NULL
);

CREATE TABLE artifacts (
    id TEXT PRIMARY KEY,
    generation_id TEXT REFERENCES submissions(generation_id) DEFERRABLE INITIALLY DEFERRED,
    kind TEXT NOT NULL,
    relative_path TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    bytes INTEGER NOT NULL CHECK (bytes >= 0),
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    access_level TEXT NOT NULL DEFAULT 'restricted',
    cleanup_state TEXT NOT NULL DEFAULT 'LIVE'
);

CREATE TABLE rule_versions (
    version TEXT PRIMARY KEY,
    manifest_ref TEXT NOT NULL REFERENCES artifacts(id),
    parser_version TEXT NOT NULL,
    ready_at INTEGER NOT NULL
);

CREATE TABLE active_rules (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    version TEXT NOT NULL REFERENCES rule_versions(version)
);

CREATE TABLE rule_pins (
    version TEXT NOT NULL REFERENCES rule_versions(version),
    owner TEXT NOT NULL,
    PRIMARY KEY (version, owner)
);

CREATE TABLE submissions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id TEXT NOT NULL UNIQUE,
    bsn_evt_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    user_no TEXT NOT NULL,
    input_ref TEXT NOT NULL REFERENCES artifacts(id),
    version TEXT NOT NULL REFERENCES rule_versions(version),
    config_ref TEXT NOT NULL REFERENCES artifacts(id),
    state TEXT NOT NULL CHECK (state IN ('PENDING','PROCESSING','DONE','FAILED','SUPERSEDED')),
    stage TEXT,
    round INTEGER NOT NULL DEFAULT 0 CHECK (round BETWEEN 0 AND 3),
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    deadline INTEGER,
    terminal_ref TEXT REFERENCES artifacts(id),
    reason TEXT,
    UNIQUE (bsn_evt_id, generation_id)
);
CREATE INDEX submissions_queue ON submissions(state, seq);
CREATE INDEX submissions_task ON submissions(task_id, seq);
CREATE INDEX submissions_business ON submissions(bsn_evt_id, seq);

CREATE TABLE latest (
    bsn_evt_id TEXT PRIMARY KEY,
    generation_id TEXT NOT NULL UNIQUE,
    FOREIGN KEY (bsn_evt_id, generation_id) REFERENCES submissions(bsn_evt_id, generation_id)
);

CREATE TABLE checkpoints (
    generation_id TEXT NOT NULL REFERENCES submissions(generation_id),
    round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
    stage TEXT NOT NULL,
    unit TEXT NOT NULL,
    status TEXT NOT NULL,
    artifact_ref TEXT NOT NULL REFERENCES artifacts(id),
    digest TEXT NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (generation_id, round, stage, unit)
);

CREATE TABLE calls (
    generation_id TEXT NOT NULL REFERENCES submissions(generation_id),
    round INTEGER NOT NULL CHECK (round BETWEEN 1 AND 3),
    stage TEXT NOT NULL,
    batch TEXT NOT NULL,
    call_no INTEGER NOT NULL CHECK (call_no > 0),
    purpose TEXT NOT NULL,
    state TEXT NOT NULL,
    request_ref TEXT REFERENCES artifacts(id),
    response_ref TEXT REFERENCES artifacts(id),
    elapsed_ms INTEGER CHECK (elapsed_ms >= 0),
    error_code TEXT,
    PRIMARY KEY (generation_id, round, stage, batch, call_no)
);

CREATE TABLE rejections (
    rejection_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE outbox (
    id INTEGER PRIMARY KEY,
    generation_id TEXT UNIQUE REFERENCES submissions(generation_id),
    rejection_id TEXT UNIQUE REFERENCES rejections(rejection_id),
    payload_ref TEXT NOT NULL REFERENCES artifacts(id),
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at INTEGER NOT NULL,
    lease_until INTEGER,
    send_deadline INTEGER NOT NULL,
    CHECK ((generation_id IS NULL) <> (rejection_id IS NULL))
);
CREATE INDEX outbox_due ON outbox(state, next_at);

CREATE TABLE deliveries (
    outbox_id INTEGER NOT NULL REFERENCES outbox(id),
    send_no INTEGER NOT NULL CHECK (send_no > 0),
    request_id TEXT UNIQUE,
    status TEXT NOT NULL,
    http_code INTEGER,
    error TEXT,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    PRIMARY KEY (outbox_id, send_no)
);

CREATE TABLE audit (
    id INTEGER PRIMARY KEY,
    outbox_id INTEGER REFERENCES outbox(id),
    generation_id TEXT REFERENCES submissions(generation_id),
    principal TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

INSERT INTO schema_migrations VALUES (1, unixepoch() * 1000);
PRAGMA user_version=1;
