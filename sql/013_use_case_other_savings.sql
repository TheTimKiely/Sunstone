SET search_path TO sunstone, public;

-- Phase 3 of docs/dashboard_five_questions_plan.md.

-- A use case's headline value rule becomes its other saving: money it saves directly, apart
-- from staff time, against its comparison group. Staff time saved is measured the same way for
-- every use case, so the old rules (cost avoided, agency price, contractor rate) are all "none"
-- now; only the two rules that added a saving keep one.
ALTER TABLE dim_use_case RENAME COLUMN headline_value_rule TO other_savings;

UPDATE dim_use_case
SET other_savings = CASE other_savings
        WHEN 'cost_avoided_plus_payment_errors_caught' THEN 'payment_errors_caught'
        WHEN 'rework_cost_of_caught_defects' THEN 'rework_avoided'
        ELSE 'none'
    END
-- Use cases added for real resources alone have no value rule, and keep none.
WHERE other_savings IS NOT NULL;

ALTER TABLE dim_use_case
    ADD CONSTRAINT dim_use_case_other_savings_check
    CHECK (other_savings IN ('none', 'payment_errors_caught', 'rework_avoided'));

-- The evidence level set how sure an outcome value had to be before it changed the old
-- headline. The dashboard's "how sure" rule is the same for every use case, so it goes.
ALTER TABLE dim_use_case DROP COLUMN evidence_level;
