CREATE TABLE dii_cost_buckets (
    scope TEXT NOT NULL,
    bucket TEXT NOT NULL,
    budget BIGINT NOT NULL CHECK (budget >= 0),
    used BIGINT NOT NULL DEFAULT 0 CHECK (used >= 0),
    PRIMARY KEY (scope, bucket)
);

CREATE TABLE dii_cost_reservations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    utc_day TEXT NOT NULL,
    campaign TEXT NOT NULL,
    reserved BIGINT NOT NULL CHECK (reserved > 0),
    actual BIGINT CHECK (actual >= 0)
);
