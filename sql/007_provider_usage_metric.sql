SET search_path TO sunstone, public;

-- Provider-reported usage metrics: hourly totals that a provider's monitoring service
-- reports, such as Amazon Bedrock's token counts in Amazon CloudWatch. They are measured
-- usage, not charges (those are in fact_cost) and not one row per request (fact_ai_usage),
-- so they have their own table. Comparing them with the bill's ConsumedQuantity is an
-- independent check of what the provider billed.

ALTER TABLE ingestion_batch DROP CONSTRAINT ingestion_batch_domain_check;
ALTER TABLE ingestion_batch ADD CONSTRAINT ingestion_batch_domain_check CHECK (
    domain IN (
        'usage',
        'cost',
        'labor',
        'billing_period',
        'contract_commitment',
        'invoice_detail',
        'provider_usage_metric'
    )
);

CREATE TABLE provider_usage_metric (
    provider text NOT NULL,                 -- aws
    source_system text NOT NULL,            -- where it came from, such as aws-cloudwatch:AWS/Bedrock
    service_name text NOT NULL,             -- the service measured, such as Amazon Bedrock
    region_id text NOT NULL,                -- such as us-east-2
    model_id text NOT NULL,                 -- such as anthropic.claude-3-haiku-20240307-v1:0
    metric_name text NOT NULL,              -- such as InputTokenCount or Invocations
    metric_unit text NOT NULL,              -- Tokens or Count
    period_start timestamptz NOT NULL,      -- start of the hour, included
    period_end timestamptz NOT NULL,        -- end of the hour, not included
    metric_value numeric NOT NULL CHECK (metric_value >= 0),
    billing_period text NOT NULL CHECK (billing_period ~ '^[0-9]{4}-[0-9]{2}$'),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    PRIMARY KEY (source_system, region_id, model_id, metric_name, period_start),
    CHECK (period_end > period_start)
);

CREATE INDEX ix_provider_usage_metric_month ON provider_usage_metric(provider, billing_period);
