SET search_path TO sunstone, public;

-- Phase 2 of docs/total_cost_of_ai_plan.md: staff time on AI.

-- The engineers' Jira issues for building and looking after the AI use cases: one row per
-- issue, with the hours worked that week. This is work on the AI itself, a cost of AI, so it is
-- kept apart from fact_task, whose rows are pieces of work that AI helped (or did not help) with
-- and whose hours feed the hours saved.
CREATE TABLE fact_ai_work_item (
    work_item_id text PRIMARY KEY,
    source_system text NOT NULL,
    source_record_id text NOT NULL,              -- the Jira issue key, such as AI-12
    division_id text NOT NULL REFERENCES dim_division(division_id),
    project_id text NOT NULL REFERENCES dim_project(project_id),
    person_id text NOT NULL REFERENCES dim_person(person_id),
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    work_type text NOT NULL CHECK (work_type IN ('Build use case', 'Look after use case')),
    week_start_date date NOT NULL,
    hours_worked numeric(8,2) NOT NULL CHECK (hours_worked > 0),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    UNIQUE (source_system, source_record_id)
);

CREATE INDEX ix_ai_work_item_use_case ON fact_ai_work_item(use_case_id, week_start_date);
CREATE INDEX ix_ai_work_item_batch ON fact_ai_work_item(ingestion_batch_id);
