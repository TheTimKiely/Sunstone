SET search_path TO sunstone, public;

-- v_cost_allocated gains the charge's model, for the Spend page's drill-down from a provider
-- to its models (dashboard_data.provider_spend_by_month). CREATE OR REPLACE VIEW can only add
-- columns at the end; the rest is as in 011.

CREATE OR REPLACE VIEW v_cost_allocated AS
SELECT
    c.cost_id,
    c.provider_name,
    c.sub_account_id,
    c.service_category,
    c.service_name,
    c.resource_id,
    c.charge_category,
    c.charge_period_start,
    c.charge_period_end,
    c.billing_period_start,
    c.billed_cost,
    c.effective_cost,
    c.list_cost,
    c.billing_currency,
    c.consumed_quantity,
    c.consumed_unit,
    c.tags,
    c.source_system,
    c.ingestion_batch_id,
    CASE
        WHEN tag.division_id IS NOT NULL THEN 'tag'
        WHEN rule.allocation_rule_id IS NOT NULL THEN 'rule'
        ELSE 'untagged'
    END AS allocation_method,
    coalesce(tag.division_id, rule.division_id) AS division_id,
    CASE WHEN tag.division_id IS NOT NULL THEN tag.project_id ELSE rule.project_id END
        AS project_id,
    CASE WHEN tag.division_id IS NOT NULL THEN tag.use_case_id ELSE rule.use_case_id END
        AS use_case_id,
    -- The rule is reported only when it decided the division, not when a tag did.
    CASE WHEN tag.division_id IS NULL THEN rule.allocation_rule_id END AS allocation_rule_id,
    CASE WHEN tag.division_id IS NULL THEN coalesce(rule.is_shared_platform, false) ELSE false END
        AS is_shared_platform,
    c.charge_description,  -- added in 011, for the value calculations' billing_charges table
    -- Added in 016: the model the provider names for the charge, from its FOCUS extension
    -- column x_Model in the raw row (Anthropic and OpenAI downloads). NULL when the row has
    -- none: every cloud charge, AI charges such as web search, and the example company's bill.
    nullif(btrim(c.source_payload ->> 'x_Model'), '') AS model
FROM fact_cost AS c
-- The tag values, with empty strings treated as missing. Upper case, because Google Cloud
-- label values must be lowercase (div-support) while the IDs are upper case (DIV-SUPPORT).
CROSS JOIN LATERAL (
    SELECT
        nullif(upper(btrim(c.tags ->> 'division')), '') AS division_id,
        nullif(upper(btrim(c.tags ->> 'project')), '') AS project_id,
        nullif(upper(btrim(c.tags ->> 'use_case')), '') AS use_case_id
) AS tag
-- The first rule that matches: an empty match column matches anything.
LEFT JOIN LATERAL (
    SELECT
        r.allocation_rule_id,
        r.division_id,
        r.project_id,
        r.use_case_id,
        r.is_shared_platform
    FROM allocation_rule AS r
    WHERE (r.match_provider_name IS NULL OR r.match_provider_name = c.provider_name)
      AND (r.match_sub_account_id IS NULL OR r.match_sub_account_id = c.sub_account_id)
      AND (r.match_service_name IS NULL OR r.match_service_name = c.service_name)
      AND (r.match_resource_id_pattern IS NULL OR c.resource_id LIKE r.match_resource_id_pattern)
      -- Rule dates are UTC days, like every Sunstone timestamp.
      AND c.charge_period_start >= (r.valid_from::timestamp AT TIME ZONE 'UTC')
      AND (r.valid_to IS NULL
           OR c.charge_period_start < (r.valid_to::timestamp AT TIME ZONE 'UTC'))
    ORDER BY r.priority, r.allocation_rule_id
    LIMIT 1
) AS rule ON true;

COMMENT ON COLUMN v_cost_allocated.model IS
'The model the provider names for the charge: the FOCUS extension column x_Model of the raw row in fact_cost.source_payload. NULL when the row names none.';
