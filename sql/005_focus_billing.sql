SET search_path TO sunstone, public;

-- All FOCUS 1.0–1.4 columns are typed; raw records and custom columns remain lossless.
-- PostgreSQL requires dependent views to be rebuilt when widening numeric
-- columns. Preserve this view's definition, owner, options, and explicit grants.
DO $migration$
DECLARE
    view_definition text;
    view_owner oid;
    view_acl aclitem[];
    view_options text[];
    permission record;
BEGIN
    SELECT pg_get_viewdef(oid), relowner, relacl, reloptions
      INTO view_definition, view_owner, view_acl, view_options
      FROM pg_class WHERE oid = 'sunstone.v_use_case_financial_summary'::regclass;
    DROP VIEW sunstone.v_use_case_financial_summary;
    ALTER TABLE sunstone.fact_cost
        ALTER COLUMN billed_cost TYPE numeric,
        ALTER COLUMN effective_cost TYPE numeric,
        ALTER COLUMN consumed_quantity TYPE numeric,
        ALTER COLUMN tags DROP NOT NULL;
    EXECUTE 'CREATE VIEW sunstone.v_use_case_financial_summary AS ' || view_definition;
    IF view_options IS NOT NULL THEN
        EXECUTE 'ALTER VIEW sunstone.v_use_case_financial_summary SET (' || array_to_string(view_options, ',') || ')';
    END IF;
    FOR permission IN SELECT * FROM aclexplode(view_acl) LOOP
        EXECUTE format('GRANT %s ON sunstone.v_use_case_financial_summary TO %s%s',
            permission.privilege_type,
            CASE WHEN permission.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(permission.grantee)) END,
            CASE WHEN permission.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
    END LOOP;
    EXECUTE format('ALTER VIEW sunstone.v_use_case_financial_summary OWNER TO %I', pg_get_userbyid(view_owner));
END;
$migration$;

ALTER TABLE ingestion_batch DROP CONSTRAINT ingestion_batch_domain_check;
ALTER TABLE ingestion_batch ADD CONSTRAINT ingestion_batch_domain_check CHECK (domain IN ('usage', 'cost', 'labor', 'billing_period', 'contract_commitment', 'invoice_detail'));
ALTER TABLE ingestion_batch
    ADD COLUMN focus_dataset text,
    ADD COLUMN focus_version text,
    ADD COLUMN source_system text,
    ADD COLUMN source_snapshot_key text,
    ADD COLUMN source_metadata jsonb,
    ADD COLUMN source_metadata_filename text,
    ADD COLUMN source_metadata_sha256 text;

CREATE TABLE provider_billing_snapshot (
    snapshot_id uuid PRIMARY KEY,
    source_system text NOT NULL,
    snapshot_key text NOT NULL,
    focus_dataset text NOT NULL,
    latest_ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    UNIQUE (source_system, snapshot_key, focus_dataset)
);

ALTER TABLE fact_cost
    ADD COLUMN allocated_method_details jsonb,
    ADD COLUMN allocated_method_id text,
    ADD COLUMN allocated_resource_id text,
    ADD COLUMN allocated_resource_name text,
    ADD COLUMN allocated_tags jsonb,
    ADD COLUMN availability_zone text,
    ADD COLUMN billing_account_id text,
    ADD COLUMN billing_account_name text,
    ADD COLUMN billing_account_type text,
    ADD COLUMN billing_period_end timestamptz,
    ADD COLUMN billing_period_start timestamptz,
    ADD COLUMN capacity_reservation_id text,
    ADD COLUMN capacity_reservation_status text,
    ADD COLUMN charge_class text,
    ADD COLUMN charge_description text,
    ADD COLUMN charge_frequency text,
    ADD COLUMN commitment_discount_category text,
    ADD COLUMN commitment_discount_id text,
    ADD COLUMN commitment_discount_name text,
    ADD COLUMN commitment_discount_quantity numeric,
    ADD COLUMN commitment_discount_status text,
    ADD COLUMN commitment_discount_type text,
    ADD COLUMN commitment_discount_unit text,
    ADD COLUMN commitment_program_eligibility_details jsonb,
    ADD COLUMN contract_applied jsonb,
    ADD COLUMN contracted_cost numeric,
    ADD COLUMN contracted_unit_price numeric,
    ADD COLUMN host_provider_name text,
    ADD COLUMN invoice_detail_id text,
    ADD COLUMN invoice_id text,
    ADD COLUMN invoice_issuer_name text,
    ADD COLUMN list_cost numeric,
    ADD COLUMN list_unit_price numeric,
    ADD COLUMN pricing_category text,
    ADD COLUMN pricing_currency text,
    ADD COLUMN pricing_currency_contracted_unit_price numeric,
    ADD COLUMN pricing_currency_effective_cost numeric,
    ADD COLUMN pricing_currency_list_unit_price numeric,
    ADD COLUMN pricing_quantity numeric,
    ADD COLUMN pricing_unit text,
    ADD COLUMN publisher_name text,
    ADD COLUMN region_id text,
    ADD COLUMN region_name text,
    ADD COLUMN resource_name text,
    ADD COLUMN resource_type text,
    ADD COLUMN service_category text,
    ADD COLUMN service_subcategory text,
    ADD COLUMN sku_id text,
    ADD COLUMN sku_meter text,
    ADD COLUMN sku_price_details jsonb,
    ADD COLUMN sku_price_id text,
    ADD COLUMN sub_account_id text,
    ADD COLUMN sub_account_name text,
    ADD COLUMN sub_account_type text,
    ADD COLUMN source_payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source_payload) = 'object'),
    ADD COLUMN provider_snapshot_id uuid REFERENCES provider_billing_snapshot(snapshot_id);
CREATE INDEX ix_cost_provider_snapshot ON fact_cost(provider_snapshot_id);
CREATE INDEX ix_cost_billing_period ON fact_cost(billing_account_id, billing_period_start, billing_period_end);
CREATE INDEX ix_cost_invoice ON fact_cost(invoice_issuer_name, invoice_id);
CREATE INDEX ix_cost_sku ON fact_cost(provider_name, sku_id);

CREATE TABLE focus_billing_period (
    record_id text PRIMARY KEY,
    billing_period_created timestamptz,
    billing_period_end timestamptz,
    billing_period_last_updated timestamptz,
    billing_period_start timestamptz,
    billing_period_status text,
    invoice_issuer_name text,
    focus_version text NOT NULL,
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    source_payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source_payload) = 'object'),
    provider_snapshot_id uuid REFERENCES provider_billing_snapshot(snapshot_id),
    UNIQUE (source_system, source_record_id)
);
CREATE INDEX ix_focus_billing_period_snapshot ON focus_billing_period(provider_snapshot_id);
CREATE INDEX ix_focus_billing_period_batch ON focus_billing_period(ingestion_batch_id);

CREATE TABLE focus_contract_commitment (
    record_id text PRIMARY KEY,
    billing_currency text,
    contract_commitment_applicability jsonb,
    contract_commitment_benefit_category text,
    contract_commitment_category text,
    contract_commitment_cost numeric,
    contract_commitment_created timestamptz,
    contract_commitment_description text,
    contract_commitment_discount_percentage numeric,
    contract_commitment_duration_type text,
    contract_commitment_fulfillment_interval text,
    contract_commitment_id text,
    contract_commitment_last_updated timestamptz,
    contract_commitment_lifecycle_status text,
    contract_commitment_model text,
    contract_commitment_offer_category text,
    contract_commitment_payment_interval text,
    contract_commitment_payment_model text,
    contract_commitment_payment_upfront_percentage numeric,
    contract_commitment_period_end timestamptz,
    contract_commitment_period_start timestamptz,
    contract_commitment_quantity numeric,
    contract_commitment_type text,
    contract_commitment_unit text,
    contract_id text,
    contract_period_end timestamptz,
    contract_period_start timestamptz,
    invoice_issuer_name text,
    pricing_currency text,
    pricing_currency_contract_commitment_cost numeric,
    provider_name text,
    focus_version text NOT NULL,
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    source_payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source_payload) = 'object'),
    provider_snapshot_id uuid REFERENCES provider_billing_snapshot(snapshot_id),
    UNIQUE (source_system, source_record_id)
);
CREATE INDEX ix_focus_contract_commitment_snapshot ON focus_contract_commitment(provider_snapshot_id);
CREATE INDEX ix_focus_contract_commitment_batch ON focus_contract_commitment(ingestion_batch_id);

CREATE TABLE focus_invoice_detail (
    record_id text PRIMARY KEY,
    billed_cost numeric,
    billing_account_id text,
    billing_currency text,
    billing_period_end timestamptz,
    billing_period_start timestamptz,
    charge_category text,
    invoice_detail_created timestamptz,
    invoice_detail_description text,
    invoice_detail_grain jsonb,
    invoice_detail_id text,
    invoice_detail_last_updated timestamptz,
    invoice_id text,
    invoice_issue_date timestamptz,
    invoice_issue_status text,
    invoice_issuer_name text,
    payment_currency text,
    payment_currency_billed_cost numeric,
    payment_currency_invoice_detail_id text,
    payment_due_date timestamptz,
    payment_terms text,
    purchase_order_number text,
    reference_invoice_id text,
    focus_version text NOT NULL,
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    source_payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source_payload) = 'object'),
    provider_snapshot_id uuid REFERENCES provider_billing_snapshot(snapshot_id),
    UNIQUE (source_system, source_record_id)
);
CREATE INDEX ix_focus_invoice_detail_snapshot ON focus_invoice_detail(provider_snapshot_id);
CREATE INDEX ix_focus_invoice_detail_batch ON focus_invoice_detail(ingestion_batch_id);

