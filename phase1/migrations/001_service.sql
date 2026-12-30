CREATE TABLE IF NOT EXISTS dii_requests (
    request_key TEXT PRIMARY KEY, signature TEXT NOT NULL, response TEXT
);
CREATE TABLE IF NOT EXISTS dii_incidents (
    id TEXT PRIMARY KEY, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dii_runs (
    id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES dii_incidents(id),
    state TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dii_events (
    run_id TEXT NOT NULL REFERENCES dii_runs(id), sequence INTEGER NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(run_id, sequence)
);
CREATE TABLE IF NOT EXISTS dii_jobs (
    run_id TEXT PRIMARY KEY REFERENCES dii_runs(id), available DOUBLE PRECISION NOT NULL,
    token TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dii_ready ON dii_jobs(available);
