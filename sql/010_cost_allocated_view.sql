SET search_path TO sunstone, public;

-- Phase 3 of docs/dashboard_unification_plan.md: every charge with its division, project and
-- use case, and how each was decided.
--
--   tag       the charge's own division tag (Tags: {"division": ..., "project": ...})
--   rule      no division tag; the first matching allocation_rule, lowest priority first,
--             in force on the charge's ChargePeriodStart
--   untagged  neither: shown as Untagged, so the share of spend allocated can be measured
--
-- Every fact_cost row appears exactly once, so totals over the view equal totals over
-- fact_cost. The rules are read at query time: changing a rule needs no reload.

CREATE VIEW v_cost_allocated AS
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
        AS is_shared_platform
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
