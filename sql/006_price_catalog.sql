SET search_path TO sunstone, public;

-- Price evidence is independent of fact_cost and all financial summary views.
CREATE TABLE price_catalog_batch (
    catalog_id uuid PRIMARY KEY,
    project_id text NOT NULL,
    currency text NOT NULL,
    period text NOT NULL,
    retrieved_at timestamptz NOT NULL,
    source_filename text NOT NULL,
    source_sha256 text NOT NULL,
    source_payload jsonb NOT NULL
);
CREATE TABLE unit_price_version (
    price_version_id text PRIMARY KEY,
    catalog_id uuid NOT NULL REFERENCES price_catalog_batch,
    service_id text NOT NULL,
    sku_id text NOT NULL,
    currency text NOT NULL,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz NOT NULL,
    usage_unit text NOT NULL,
    base_unit text NOT NULL,
    base_unit_conversion_factor numeric NOT NULL CHECK (base_unit_conversion_factor > 0),
    tiers jsonb NOT NULL,
    source_payload jsonb NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_to > valid_from)
);
CREATE INDEX ix_price_catalog_lookup ON price_catalog_batch(project_id, period, currency, retrieved_at DESC);
CREATE INDEX ix_price_version_lookup ON unit_price_version(sku_id, currency, valid_from, valid_to);
