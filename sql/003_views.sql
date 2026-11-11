SET search_path TO sunstone, public;

CREATE OR REPLACE VIEW v_use_case_operational_summary AS
WITH usage_agg AS (
    SELECT
        use_case_id,
        count(*) AS ai_invocations,
        count(*) FILTER (WHERE successful) AS successful_invocations,
        sum(coalesce(input_tokens, 0)) AS input_tokens,
        sum(coalesce(output_tokens, 0)) AS output_tokens,
        avg(latency_ms) AS avg_latency_ms
    FROM fact_ai_usage
    GROUP BY use_case_id
),
labor_agg AS (
    SELECT
        use_case_id,
        sum(minutes_spent) FILTER (WHERE measurement_context = 'BASELINE') AS baseline_minutes,
        sum(minutes_spent) FILTER (WHERE measurement_context = 'AI_ASSISTED') AS assisted_minutes,
        avg(loaded_hourly_rate) FILTER (WHERE loaded_hourly_rate IS NOT NULL) AS avg_loaded_hourly_rate
    FROM fact_labor
    GROUP BY use_case_id
)
SELECT
    u.use_case_id,
    u.name AS use_case_name,
    coalesce(a.ai_invocations, 0) AS ai_invocations,
    coalesce(a.successful_invocations, 0) AS successful_invocations,
    coalesce(a.input_tokens, 0) AS input_tokens,
    coalesce(a.output_tokens, 0) AS output_tokens,
    a.avg_latency_ms,
    l.baseline_minutes,
    l.assisted_minutes,
    CASE
        WHEN l.baseline_minutes IS NOT NULL AND l.assisted_minutes IS NOT NULL
        THEN (l.baseline_minutes - l.assisted_minutes) / 60.0
    END AS observed_capacity_hours_released,
    l.avg_loaded_hourly_rate
FROM dim_use_case u
LEFT JOIN usage_agg a USING (use_case_id)
LEFT JOIN labor_agg l USING (use_case_id);

CREATE OR REPLACE VIEW v_use_case_financial_summary AS
WITH currencies AS (
    SELECT use_case_id, billing_currency AS currency FROM fact_cost
    UNION
    SELECT use_case_id, currency FROM fact_financial_realization
    UNION
    SELECT use_case_id, currency FROM fact_risk WHERE currency IS NOT NULL
),
cost_agg AS (
    SELECT use_case_id, billing_currency AS currency, sum(effective_cost) AS total_effective_cost
    FROM fact_cost
    GROUP BY use_case_id, billing_currency
),
realized_agg AS (
    SELECT use_case_id, currency, sum(amount) AS realized_value
    FROM fact_financial_realization
    WHERE evidence_class = 'FINANCIAL'
    GROUP BY use_case_id, currency
),
risk_agg AS (
    SELECT
        use_case_id,
        currency,
        sum(coalesce(residual_likelihood, 0) * coalesce(residual_impact_amount, 0)) AS residual_expected_loss
    FROM fact_risk
    WHERE currency IS NOT NULL
    GROUP BY use_case_id, currency
)
SELECT
    u.use_case_id,
    u.name AS use_case_name,
    c.currency,
    coalesce(k.total_effective_cost, 0) AS total_effective_cost,
    coalesce(r.realized_value, 0) AS financially_realized_value,
    coalesce(x.residual_expected_loss, 0) AS residual_expected_loss,
    coalesce(r.realized_value, 0)
        - coalesce(k.total_effective_cost, 0)
        - coalesce(x.residual_expected_loss, 0) AS risk_adjusted_net_realized_value
FROM dim_use_case u
JOIN currencies c USING (use_case_id)
LEFT JOIN cost_agg k ON k.use_case_id = c.use_case_id AND k.currency = c.currency
LEFT JOIN realized_agg r ON r.use_case_id = c.use_case_id AND r.currency = c.currency
LEFT JOIN risk_agg x ON x.use_case_id = c.use_case_id AND x.currency = c.currency;

CREATE OR REPLACE VIEW v_evidence_inventory AS
SELECT 'value_claim'::text AS evidence_domain, use_case_id, evidence_class, count(*) AS record_count
FROM fact_value_claim
GROUP BY use_case_id, evidence_class
UNION ALL
SELECT 'financial_realization', use_case_id, evidence_class, count(*)
FROM fact_financial_realization
GROUP BY use_case_id, evidence_class
UNION ALL
SELECT 'risk', use_case_id, evidence_class, count(*)
FROM fact_risk
GROUP BY use_case_id, evidence_class
UNION ALL
SELECT 'labor', use_case_id, evidence_class, count(*)
FROM fact_labor
GROUP BY use_case_id, evidence_class
UNION ALL
SELECT 'ai_usage', use_case_id, evidence_class, count(*)
FROM fact_ai_usage
GROUP BY use_case_id, evidence_class;
