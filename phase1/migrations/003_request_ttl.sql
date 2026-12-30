ALTER TABLE dii_requests ADD COLUMN created_at DOUBLE PRECISION;
CREATE INDEX IF NOT EXISTS dii_requests_created_at ON dii_requests(created_at);
