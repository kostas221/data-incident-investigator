ALTER TABLE dii_runs ADD COLUMN created_at TEXT;
CREATE INDEX dii_history ON dii_runs(created_at DESC, id DESC);
