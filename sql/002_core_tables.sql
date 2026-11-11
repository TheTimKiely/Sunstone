SET search_path TO sunstone, public;

CREATE TABLE IF NOT EXISTS dim_business_process (
    business_process_id text PRIMARY KEY,
    name text NOT NULL,
    description text,
    owner_name text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dim_use_case (
    use_case_id text PRIMARY KEY,
    name text NOT NULL,
    description text,
    business_process_id text REFERENCES dim_business_process(business_process_id),
    executive_sponsor text,
    business_owner text,
    technical_owner text,
    risk_owner text,
    strategic_objective text,
    baseline_process text,
    lifecycle_stage text NOT NULL DEFAULT 'DISCOVERY'
        CHECK (lifecycle_stage IN ('DISCOVERY','PILOT','PRODUCTION','SCALED','PAUSED','RETIRED')),
    success_threshold jsonb NOT NULL DEFAULT '{}'::jsonb,
    risk_threshold jsonb NOT NULL DEFAULT '{}'::jsonb,
    scale_threshold jsonb NOT NULL DEFAULT '{}'::jsonb,
    stop_threshold jsonb NOT NULL DEFAULT '{}'::jsonb,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dim_ai_workload (
    workload_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    name text NOT NULL,
    provider text,
    environment text NOT NULL DEFAULT 'unknown',
    architecture_notes text,
    active boolean NOT NULL DEFAULT true,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ai_value_metric (
    metric_id text PRIMARY KEY,
    executive_question text NOT NULL,
    dimension text NOT NULL,
    metric_name text NOT NULL,
    definition text NOT NULL,
    calculation_expression text,
    unit text,
    source_required text[] NOT NULL DEFAULT ARRAY[]::text[],
    evidence_class text CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    owner_name text,
    current_status text NOT NULL DEFAULT 'MISSING_DATA'
        CHECK (current_status IN ('MISSING_DATA','MANUAL','PARTIAL','AUTOMATED','RETIRED')),
    confidence_score numeric(5,4) CHECK (confidence_score BETWEEN 0 AND 1),
    measurement_frequency text,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fact_ai_usage (
    usage_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text NOT NULL REFERENCES dim_ai_workload(workload_id),
    task_id text,
    experiment_id text,
    occurred_at timestamptz NOT NULL,
    provider text NOT NULL,
    model_id text NOT NULL,
    operation_name text,
    input_tokens bigint CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens IS NULL OR output_tokens >= 0),
    latency_ms numeric(18,3) CHECK (latency_ms IS NULL OR latency_ms >= 0),
    successful boolean NOT NULL,
    error_code text,
    tool_calls integer CHECK (tool_calls IS NULL OR tool_calls >= 0),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_cost (
    cost_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    charge_period_start timestamptz NOT NULL,
    charge_period_end timestamptz NOT NULL,
    provider_name text NOT NULL,
    service_name text,
    charge_category text,
    billing_currency text NOT NULL,
    billed_cost numeric(20,8),
    effective_cost numeric(20,8) NOT NULL,
    consumed_quantity numeric(24,8),
    consumed_unit text,
    resource_id text,
    tags jsonb NOT NULL DEFAULT '{}'::jsonb,
    focus_version text,
    evidence_class text NOT NULL DEFAULT 'FINANCIAL'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    CHECK (charge_period_end >= charge_period_start),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_task (
    task_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    business_process_id text REFERENCES dim_business_process(business_process_id),
    experiment_id text,
    external_task_key text,
    task_type text NOT NULL,
    started_at timestamptz,
    completed_at timestamptz,
    status text,
    human_review_required boolean,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    CHECK (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_evaluation (
    evaluation_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    task_id text,
    usage_id text,
    metric_name text NOT NULL,
    score numeric(18,6),
    threshold numeric(18,6),
    passed boolean,
    evaluator_type text,
    evaluator_name text,
    evaluated_at timestamptz NOT NULL,
    notes text,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_labor (
    labor_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    task_id text,
    experiment_id text,
    person_key text,
    role_name text,
    activity_type text NOT NULL,
    measurement_context text NOT NULL
        CHECK (measurement_context IN ('BASELINE','AI_ASSISTED','OTHER')),
    minutes_spent numeric(18,4) NOT NULL CHECK (minutes_spent >= 0),
    loaded_hourly_rate numeric(18,4) CHECK (loaded_hourly_rate IS NULL OR loaded_hourly_rate >= 0),
    currency text,
    occurred_at timestamptz NOT NULL,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    notes text,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_outcome (
    outcome_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    task_id text,
    outcome_type text NOT NULL,
    successful boolean,
    metric_name text,
    metric_value numeric(24,8),
    unit text,
    occurred_at timestamptz NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_risk (
    risk_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text REFERENCES dim_ai_workload(workload_id),
    task_id text,
    risk_category text NOT NULL,
    scenario text NOT NULL,
    inherent_likelihood numeric(8,6) CHECK (inherent_likelihood BETWEEN 0 AND 1),
    inherent_impact_amount numeric(20,4) CHECK (inherent_impact_amount IS NULL OR inherent_impact_amount >= 0),
    residual_likelihood numeric(8,6) CHECK (residual_likelihood BETWEEN 0 AND 1),
    residual_impact_amount numeric(20,4) CHECK (residual_impact_amount IS NULL OR residual_impact_amount >= 0),
    currency text,
    severity text,
    risk_appetite_status text NOT NULL DEFAULT 'UNASSESSED'
        CHECK (risk_appetite_status IN ('UNASSESSED','WITHIN_APPETITE','NEAR_LIMIT','OUTSIDE_APPETITE','PROHIBITED')),
    identified_at timestamptz NOT NULL,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    notes text,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_control_test (
    control_test_id text PRIMARY KEY,
    risk_id text NOT NULL REFERENCES fact_risk(risk_id),
    control_id text NOT NULL,
    control_name text NOT NULL,
    test_result text NOT NULL CHECK (test_result IN ('PASS','FAIL','PARTIAL','NOT_TESTED')),
    effectiveness_score numeric(5,4) CHECK (effectiveness_score BETWEEN 0 AND 1),
    tested_at timestamptz NOT NULL,
    evidence_class text NOT NULL DEFAULT 'OBSERVED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    notes text,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_value_claim (
    claim_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    period_start date NOT NULL,
    period_end date NOT NULL,
    value_type text NOT NULL,
    amount numeric(20,4) NOT NULL,
    currency text NOT NULL,
    realization_status text NOT NULL DEFAULT 'POTENTIAL'
        CHECK (realization_status IN ('POTENTIAL','CALCULATED','VALIDATED','REALIZED','REJECTED')),
    methodology text,
    confidence_score numeric(5,4) CHECK (confidence_score BETWEEN 0 AND 1),
    evidence_class text NOT NULL
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (period_end >= period_start),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_financial_realization (
    realization_id text PRIMARY KEY,
    claim_id text REFERENCES fact_value_claim(claim_id),
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    period_start date NOT NULL,
    period_end date NOT NULL,
    realization_type text NOT NULL,
    amount numeric(20,4) NOT NULL,
    currency text NOT NULL,
    gl_account text,
    booked_at timestamptz,
    evidence_class text NOT NULL DEFAULT 'FINANCIAL'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    notes text,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    CHECK (period_end >= period_start),
    UNIQUE (source_system, source_record_id)
);

CREATE TABLE IF NOT EXISTS fact_portfolio_decision (
    decision_id text PRIMARY KEY,
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    decision_date date NOT NULL,
    decision_type text NOT NULL
        CHECK (decision_type IN ('APPROVE','SCALE','CHANGE','HOLD','PAUSE','KILL','REVIEW')),
    decision_owner text NOT NULL,
    rationale text NOT NULL,
    expected_incremental_investment numeric(20,4),
    expected_value numeric(20,4),
    no_action_exposure numeric(20,4),
    currency text,
    confidence_score numeric(5,4) CHECK (confidence_score BETWEEN 0 AND 1),
    evidence_class text NOT NULL DEFAULT 'MODELED'
        CHECK (evidence_class IN ('OBSERVED','FINANCIAL','BENCHMARK','CALCULATED','MODELED')),
    source_system text NOT NULL,
    source_record_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_record_id)
);

CREATE INDEX IF NOT EXISTS ix_ai_usage_use_case_time ON fact_ai_usage(use_case_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_ai_usage_workload_time ON fact_ai_usage(workload_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_ai_usage_task ON fact_ai_usage(task_id);
CREATE INDEX IF NOT EXISTS ix_cost_use_case_period ON fact_cost(use_case_id, charge_period_start, charge_period_end);
CREATE INDEX IF NOT EXISTS ix_cost_workload_period ON fact_cost(workload_id, charge_period_start, charge_period_end);
CREATE INDEX IF NOT EXISTS ix_task_use_case ON fact_task(use_case_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_task ON fact_evaluation(task_id);
CREATE INDEX IF NOT EXISTS ix_labor_use_case_context ON fact_labor(use_case_id, measurement_context);
CREATE INDEX IF NOT EXISTS ix_labor_task ON fact_labor(task_id);
CREATE INDEX IF NOT EXISTS ix_outcome_use_case_time ON fact_outcome(use_case_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_risk_use_case ON fact_risk(use_case_id);
CREATE INDEX IF NOT EXISTS ix_value_claim_use_case_period ON fact_value_claim(use_case_id, period_start, period_end);
CREATE INDEX IF NOT EXISTS ix_realization_use_case_period ON fact_financial_realization(use_case_id, period_start, period_end);
CREATE INDEX IF NOT EXISTS ix_portfolio_decision_use_case_date ON fact_portfolio_decision(use_case_id, decision_date);
