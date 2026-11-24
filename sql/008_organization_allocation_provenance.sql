SET search_path TO sunstone, public;

-- Phase 1 of docs/dashboard_unification_plan.md: the organization, allocation rules,
-- measurement periods and provenance events.

-- The organization -----------------------------------------------------------------------

-- A division: the main lens of the dashboard. Every cost, task and outcome belongs to one.
CREATE TABLE dim_division (
    division_id text PRIMARY KEY,                -- such as DIV-SUPPORT
    division_name text NOT NULL,                 -- such as Customer Support
    work_system text,                            -- where its work is tracked, such as Zendesk
    primary_value_type text,                     -- what AI is expected to improve there
    source_system text NOT NULL,
    ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A project: a body of work inside one division.
CREATE TABLE dim_project (
    project_id text PRIMARY KEY,                 -- such as PRJ-SUPPORT-01
    project_name text NOT NULL,
    division_id text NOT NULL REFERENCES dim_division(division_id),
    source_system text NOT NULL,
    ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A person whose time is costed: their division, role and loaded hourly rate.
CREATE TABLE dim_person (
    person_id text PRIMARY KEY,                  -- such as EMP-001
    person_name text NOT NULL,
    division_id text NOT NULL REFERENCES dim_division(division_id),
    job_title text,
    loaded_hourly_rate numeric(18,4) NOT NULL CHECK (loaded_hourly_rate >= 0),
    currency text NOT NULL DEFAULT 'USD',
    ai_seat_start_date date,                     -- when they got an AI assistant seat, if ever
    source_system text NOT NULL,
    ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id)
);

-- Use cases gain their place in the organization and their value rules.
ALTER TABLE dim_use_case
    ADD COLUMN division_id text REFERENCES dim_division(division_id),
    ADD COLUMN project_id text REFERENCES dim_project(project_id),
    ADD COLUMN ai_tool text,                     -- such as AI assistant seat, or model API
    ADD COLUMN value_unit text,                  -- the unit of work valued, such as ticket resolved
    ADD COLUMN headline_value_rule text,
    ADD COLUMN outcome_metric text,              -- such as renewal rate, or deal win rate
    ADD COLUMN evidence_level numeric(4,3) CHECK (evidence_level > 0 AND evidence_level < 1),
    ADD COLUMN realization_rate numeric(4,3) CHECK (realization_rate >= 0 AND realization_rate <= 1);

-- Measurement periods --------------------------------------------------------------------

-- The months compared: a baseline before AI and the AI period, per division or use case.
-- Time ranges are start-inclusive, end-exclusive, like FOCUS periods.
CREATE TABLE measurement_period (
    measurement_period_id text PRIMARY KEY,      -- such as DIV-SUPPORT:baseline
    period_type text NOT NULL CHECK (period_type IN ('baseline', 'ai')),
    division_id text REFERENCES dim_division(division_id),
    use_case_id text REFERENCES dim_use_case(use_case_id),
    period_start date NOT NULL,
    period_end date NOT NULL,
    source_system text NOT NULL,
    CHECK (period_end > period_start),
    CHECK (division_id IS NOT NULL OR use_case_id IS NOT NULL)
);

-- Allocation -----------------------------------------------------------------------------

-- How a charge without a division tag is attributed: the first matching rule, by priority.
-- Each match column left empty matches anything; a rule must set at least one.
CREATE TABLE allocation_rule (
    allocation_rule_id text PRIMARY KEY,         -- such as aws-email-workload
    priority integer NOT NULL,                   -- lower runs first
    description text NOT NULL,                   -- why the rule exists, in plain words
    match_provider_name text,                    -- FOCUS ProviderName, such as AWS
    match_sub_account_id text,                   -- FOCUS SubAccountId: AWS account or Google project
    match_service_name text,                     -- FOCUS ServiceName, matched exactly
    match_resource_id_pattern text,              -- SQL LIKE pattern on FOCUS ResourceId
    division_id text NOT NULL REFERENCES dim_division(division_id),
    project_id text REFERENCES dim_project(project_id),
    use_case_id text REFERENCES dim_use_case(use_case_id),
    is_shared_platform boolean NOT NULL DEFAULT false,  -- tooling shared by the company
    valid_from date NOT NULL,
    valid_to date,                               -- empty: still in force
    CHECK (num_nonnulls(match_provider_name, match_sub_account_id, match_service_name,
                        match_resource_id_pattern) > 0),
    CHECK (valid_to IS NULL OR valid_to > valid_from)
);

-- The view v_cost_allocated (tag first, then rule, then Untagged) comes with Phase 3,
-- once the rules for your resources are written.

-- Provenance -----------------------------------------------------------------------------

-- data/provenance/events.jsonl, loaded so the dashboard can trace any figure to its source.
-- One row per event; field meanings are in CLAUDE.md and src/sunstone/provenance.py.
CREATE TABLE provenance_events (
    event_id uuid PRIMARY KEY,
    run_id text NOT NULL,
    event_time_utc timestamptz NOT NULL,
    event_type text NOT NULL CHECK (
        event_type IN ('api_request', 'file_download', 'file_generation', 'file_load',
                       'transformation', 'calculation')
    ),
    provider text NOT NULL,                      -- aws, gcp, or sunstone for generated data
    source text NOT NULL,
    request_parameters jsonb NOT NULL DEFAULT '{}'::jsonb,
    destination text,
    row_count bigint,
    size_bytes bigint,
    sha256 text,
    focus_version text,
    billing_period text,
    duration_seconds numeric(12,3),
    status text NOT NULL CHECK (status IN ('success', 'failure')),
    error_message text,
    inputs text[] NOT NULL DEFAULT '{}'
);

CREATE INDEX ix_provenance_events_sha256 ON provenance_events(sha256);
CREATE INDEX ix_provenance_events_run ON provenance_events(run_id);
