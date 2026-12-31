CREATE TABLE IF NOT EXISTS dii_provider_calls (
    run_id TEXT NOT NULL REFERENCES dii_runs(id),
    slot TEXT NOT NULL, request_hash TEXT NOT NULL,
    reserved INTEGER NOT NULL, receipt TEXT, response TEXT,
    PRIMARY KEY (run_id, slot)
);
