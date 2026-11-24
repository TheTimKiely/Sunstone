SET search_path TO sunstone, public;

-- Phase 2 of docs/dashboard_unification_plan.md: tables for the company's operations, shaped
-- like the source data so the value calculations can read every column they need. Each row
-- records its source system and the load (ingestion batch) that brought it in.

ALTER TABLE ingestion_batch DROP CONSTRAINT ingestion_batch_domain_check;
ALTER TABLE ingestion_batch ADD CONSTRAINT ingestion_batch_domain_check CHECK (
    domain IN (
        'usage',
        'cost',
        'labor',
        'billing_period',
        'contract_commitment',
        'invoice_detail',
        'provider_usage_metric',
        'operations'
    )
);

-- Tasks: one unit of work in a work system (Zendesk, Salesforce, Jira), with or without AI.
ALTER TABLE fact_task
    ADD COLUMN division_id text REFERENCES dim_division(division_id),
    ADD COLUMN project_id text REFERENCES dim_project(project_id),
    ADD COLUMN person_id text REFERENCES dim_person(person_id),
    ADD COLUMN complexity text,
    ADD COLUMN hands_on_hours numeric(12,4) CHECK (hands_on_hours >= 0),
    ADD COLUMN needed_rework boolean,
    ADD COLUMN quality_score numeric(6,3),
    ADD COLUMN quality_status text,              -- first_time, after_rework, abandoned, value_lost
    ADD COLUMN measurement_period text,          -- baseline or ai_period
    ADD COLUMN assignment_group text,            -- ai_supported, holdout (the no-AI group) or not_applicable
    ADD COLUMN ai_was_used boolean,
    ADD COLUMN ai_request_count integer CHECK (ai_request_count >= 0),
    ADD COLUMN customer_id text,
    ADD COLUMN deal_id text,
    ADD COLUMN lead_id text,
    ADD COLUMN rework_of_task_id text,           -- a rework task points to the original task
    ADD COLUMN shipped_at timestamptz,
    ADD COLUMN ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id);

-- AI usage events gain who made the request and what it cost.
ALTER TABLE fact_ai_usage
    ADD COLUMN person_id text REFERENCES dim_person(person_id),
    ADD COLUMN usage_cost numeric(20,8),
    ADD COLUMN currency text;

-- Hours a person worked on a project in a week.
CREATE TABLE fact_timesheet (
    timesheet_entry_id text PRIMARY KEY,
    person_id text NOT NULL REFERENCES dim_person(person_id),
    project_id text NOT NULL REFERENCES dim_project(project_id),
    week_start_date date NOT NULL,
    hours_worked numeric(8,2) NOT NULL CHECK (hours_worked >= 0),
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A sales opportunity and how it ended, with which steps had AI support.
CREATE TABLE fact_sales_deal (
    deal_id text PRIMARY KEY,
    customer_id text,
    lead_id text,
    person_id text REFERENCES dim_person(person_id),
    project_id text REFERENCES dim_project(project_id),
    created_date date NOT NULL,
    close_date date,
    deal_outcome text NOT NULL,                  -- won, lost or open
    list_price numeric(20,4),
    discount_percent numeric(8,4),
    deal_amount numeric(20,4),
    cost_to_deliver numeric(20,4),
    deal_margin numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    measurement_period text,
    assignment_group text,                       -- ai_supported, holdout or mixed
    lead_qualification_assignment_group text,
    proposal_and_quote_assignment_group text,
    follow_up_assignment_group text,
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A sales lead and whether it was qualified.
CREATE TABLE fact_lead (
    lead_id text PRIMARY KEY,
    created_at timestamptz NOT NULL,
    qualification_task_id text,
    was_qualified boolean,
    deal_id text,
    lead_qualification_assignment_group text,
    measurement_period text,
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A customer subscription and its renewal: the retention outcome.
CREATE TABLE fact_customer_subscription (
    customer_id text PRIMARY KEY,
    subscription_start_date date NOT NULL,
    monthly_recurring_revenue numeric(20,4),
    renewal_date date,
    renewal_outcome text,
    cancellation_date date,
    cancellation_reason text,
    assignment_group text,
    annual_margin numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A code defect, and whether code review caught it.
CREATE TABLE fact_defect (
    defect_id text PRIMARY KEY,
    code_review_task_id text,
    was_caught_in_review boolean,
    rework_hours_if_not_caught numeric(12,4),
    found_at timestamptz,
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- A payment error, and whether invoice checking caught it.
CREATE TABLE fact_payment_error (
    payment_error_id text PRIMARY KEY,
    task_id text,
    error_amount numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    was_caught boolean,
    found_at timestamptz,
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

-- Overtime and contractor spend per division and month.
CREATE TABLE fact_overtime_contractor_month (
    month_start_date date NOT NULL,
    division_id text NOT NULL REFERENCES dim_division(division_id),
    overtime_hours numeric(12,2),
    overtime_cost numeric(20,4),
    contractor_hours numeric(12,2),
    contractor_cost numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    PRIMARY KEY (month_start_date, division_id)
);

-- Planned and actual headcount per division and month.
CREATE TABLE fact_headcount_plan_month (
    month_start_date date NOT NULL,
    division_id text NOT NULL REFERENCES dim_division(division_id),
    planned_headcount numeric(8,2),
    actual_headcount numeric(8,2),
    planned_hire_annual_cost numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    PRIMARY KEY (month_start_date, division_id)
);

-- The general ledger per division, account category and month: actual against budget.
CREATE TABLE fact_ledger_month (
    month_start_date date NOT NULL,
    division_id text NOT NULL REFERENCES dim_division(division_id),
    account_category text NOT NULL,
    actual_amount numeric(20,4),
    budget_amount numeric(20,4),
    currency text NOT NULL DEFAULT 'USD',
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    PRIMARY KEY (month_start_date, division_id, account_category)
);

-- What an outside agency charges per content asset: the comparison for content drafting.
CREATE TABLE ref_agency_price (
    asset_type text PRIMARY KEY,
    agency_price numeric(20,4) NOT NULL,
    currency text NOT NULL DEFAULT 'USD',
    price_basis text,
    source_system text NOT NULL,
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id)
);

CREATE INDEX ix_task_division_created ON fact_task(division_id, started_at);
CREATE INDEX ix_task_batch ON fact_task(ingestion_batch_id);
