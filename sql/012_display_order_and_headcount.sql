SET search_path TO sunstone, public;

-- Phase 4 of docs/dashboard_unification_plan.md.

-- The organization's own reporting order (for example Sales, Marketing, Customer Support),
-- which charts and tables follow. Loaded from the order of the source file's rows; empty
-- sorts last, by ID.
ALTER TABLE dim_division ADD COLUMN display_order integer;
ALTER TABLE dim_project ADD COLUMN display_order integer;
ALTER TABLE dim_use_case ADD COLUMN display_order integer;

-- A headcount counts people, so it is a whole number.
ALTER TABLE fact_headcount_plan_month
    ALTER COLUMN planned_headcount TYPE integer USING planned_headcount::integer,
    ALTER COLUMN actual_headcount TYPE integer USING actual_headcount::integer;
