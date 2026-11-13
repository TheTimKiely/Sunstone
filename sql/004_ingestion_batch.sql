SET search_path TO sunstone, public;

-- One batch per successful file import, including reimports of identical bytes.
-- Counts describe the input file; facts point to their latest importing batch.
CREATE TABLE IF NOT EXISTS ingestion_batch (
    ingestion_batch_id uuid PRIMARY KEY,
    domain text NOT NULL CHECK (domain IN ('usage', 'cost', 'labor')),
    source_filename text NOT NULL CHECK (length(btrim(source_filename)) > 0),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    ingested_at timestamptz NOT NULL DEFAULT now(),
    record_count bigint NOT NULL CHECK (record_count >= 0),
    transformation_version text NOT NULL CHECK (length(btrim(transformation_version)) > 0)
);

-- Existing records retain NULL: their original file metadata is unknown.
ALTER TABLE fact_ai_usage
    ADD COLUMN IF NOT EXISTS ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id);
ALTER TABLE fact_cost
    ADD COLUMN IF NOT EXISTS ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id);
ALTER TABLE fact_labor
    ADD COLUMN IF NOT EXISTS ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id);

CREATE INDEX IF NOT EXISTS ix_ai_usage_ingestion_batch ON fact_ai_usage(ingestion_batch_id);
CREATE INDEX IF NOT EXISTS ix_cost_ingestion_batch ON fact_cost(ingestion_batch_id);
CREATE INDEX IF NOT EXISTS ix_labor_ingestion_batch ON fact_labor(ingestion_batch_id);
