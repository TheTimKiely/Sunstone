SET search_path TO sunstone, public;

-- What each table holds, how it joins, and what its data can and cannot show, stored in the
-- database itself with COMMENT ON. The MCP server returns these descriptions with every table
-- it lists or describes, and with every query result, so an AI assistant reads them before it
-- draws conclusions (docs/MCP_SERVER.md, "Controls"). DBeaver and psql (\d+) show them too.
--
-- The descriptions are part of the data's definition: when a table or the data in it changes
-- meaning, update its description in a new migration. tests/test_postgres_mcp_server.py fails
-- if any table or view in schema sunstone has no description.

-- Cloud billing -----------------------------------------------------------------------------

COMMENT ON TABLE fact_cost IS
'One row per FOCUS charge: one service, SKU and resource over one charge period, usually a day. Columns are FOCUS names in snake case (BilledCost is billed_cost). Rows loaded from a provider''s FOCUS export have provider_snapshot_id set. The example company''s bill (source_system sunstone-example:billing) is synthetic, and is most of the rows. Limits: the real AWS and Google Cloud bills are small and can be fully offset by credits, so check billed_cost against the effective_cost of Usage charges before drawing conclusions about real spend. Add amounts only within one billing_currency.';
COMMENT ON COLUMN fact_cost.provider_name IS
'FOCUS ProviderName, or ServiceProviderName from FOCUS 1.3 on: the company that provides the service, such as AWS or Google Cloud.';
COMMENT ON COLUMN fact_cost.service_name IS
'FOCUS ServiceName: the product as the provider bills it, such as Amazon Bedrock or Vertex AI.';
COMMENT ON COLUMN fact_cost.service_category IS
'FOCUS ServiceCategory, such as Compute or AI and Machine Learning. Providers fill it inconsistently: AWS files Amazon Bedrock under Other, and Google Cloud leaves it empty. src/sunstone/ai_services.py defines which services count as AI.';
COMMENT ON COLUMN fact_cost.charge_category IS
'FOCUS ChargeCategory: Usage, Purchase, Tax, Credit (negative amounts) or Adjustment.';
COMMENT ON COLUMN fact_cost.charge_period_start IS
'FOCUS ChargePeriodStart: start of the period the charge covers, UTC, included.';
COMMENT ON COLUMN fact_cost.charge_period_end IS
'FOCUS ChargePeriodEnd: end of the period the charge covers, UTC, not included.';
COMMENT ON COLUMN fact_cost.billing_period_start IS
'FOCUS BillingPeriodStart: the first moment of the invoice month the charge belongs to, UTC.';
COMMENT ON COLUMN fact_cost.billed_cost IS
'FOCUS BilledCost: the amount on the invoice, after credits and discounts. The figure to reconcile with the provider''s console.';
COMMENT ON COLUMN fact_cost.effective_cost IS
'FOCUS EffectiveCost: cost after discounts, with up-front commitment purchases spread over the period they cover. The fairest basis for comparing what workloads cost.';
COMMENT ON COLUMN fact_cost.list_cost IS
'FOCUS ListCost: cost at the public on-demand price, before any discount.';
COMMENT ON COLUMN fact_cost.contracted_cost IS
'FOCUS ContractedCost: cost at negotiated rates, before commitment discounts.';
COMMENT ON COLUMN fact_cost.billing_currency IS
'FOCUS BillingCurrency of every amount in the row. Never add amounts in different currencies.';
COMMENT ON COLUMN fact_cost.consumed_quantity IS
'FOCUS ConsumedQuantity: how much was used, in consumed_unit. Compare or add quantities only with the same unit.';
COMMENT ON COLUMN fact_cost.tags IS
'FOCUS Tags as JSON, such as {"division": "DIV-SALES", "project": "PRJ-SALES-01"}. An empty object means the charge is untagged.';
COMMENT ON COLUMN fact_cost.source_system IS
'Where the row came from: a provider''s FOCUS export, or sunstone-example:billing for the synthetic example company.';

COMMENT ON VIEW v_cost_allocated IS
'Every fact_cost charge exactly once, with the division, project and use case it belongs to and how that was decided. Totals over this view equal totals over fact_cost.';
COMMENT ON COLUMN v_cost_allocated.allocation_method IS
'How the division was decided: tag (the charge''s own tags), rule (an allocation_rule) or untagged (neither).';
COMMENT ON COLUMN v_cost_allocated.is_shared_platform IS
'True when a rule marks the charge as tooling shared by the whole company, not one division''s own spend.';

COMMENT ON TABLE provider_billing_snapshot IS
'One row per provider billing month loaded from a FOCUS export, pointing to the load that last replaced it. fact_cost.provider_snapshot_id points here.';
COMMENT ON TABLE focus_billing_period IS
'FOCUS 1.4 billing period dataset: one row per provider billing period and its status. Empty unless a provider export includes it.';
COMMENT ON TABLE focus_contract_commitment IS
'FOCUS 1.3 and later contract commitment dataset: commitments such as savings plans and their terms. Empty unless a provider export includes it.';
COMMENT ON TABLE focus_invoice_detail IS
'FOCUS 1.4 invoice detail dataset: invoice lines with their billed cost. Empty unless a provider export includes it.';
COMMENT ON TABLE provider_usage_metric IS
'Hourly usage measured by a provider''s monitoring, such as Amazon Bedrock calls and tokens from Amazon CloudWatch. Measured usage, not charges: compare it with fact_cost.consumed_quantity to check what was billed. Calls and tokens are different units (metric_unit) and are never added together.';
COMMENT ON TABLE price_catalog_batch IS
'One retrieved public price list (Google Cloud), dated. Used only for estimates, never for reported costs.';
COMMENT ON TABLE unit_price_version IS
'Public unit prices by SKU and date range, from price_catalog_batch. Used only for estimates, never for reported costs.';
COMMENT ON TABLE allocation_rule IS
'Rules that assign a charge without a division tag to a division, loaded from src/sunstone/config/allocation_rules.toml. v_cost_allocated applies the first matching rule by priority.';

-- AI usage and the work it supports ----------------------------------------------------------

COMMENT ON TABLE fact_ai_usage IS
'One row per AI request (one call to a model): when, for which use case, AI tool (workload_id) and task, the model, tokens and usage_cost. Joins: task_id to fact_task.task_id (not a declared foreign key), workload_id to dim_ai_workload, use_case_id to dim_use_case. The example company''s rows (source_system AI tool usage log) are synthetic. Limits: each request''s model is chosen at random, independent of the task''s complexity, rework and quality, so this data cannot show whether the model affects quality; it can show what each model costs. successful is true on every example-company row, so it says nothing about failures. Requests made for rework tasks are included.';
COMMENT ON COLUMN fact_ai_usage.model_id IS
'The model that served the request. In the example company: Small model or Large model, chosen at random for each request, so one task can use both.';
COMMENT ON COLUMN fact_ai_usage.usage_cost IS
'What the request cost, in currency. Usage cost of the AI tool, not a FOCUS cloud charge.';
COMMENT ON COLUMN fact_ai_usage.task_id IS
'The fact_task row the request was made for. Not a declared foreign key.';
COMMENT ON COLUMN fact_ai_usage.successful IS
'Whether the request succeeded. True on every example-company row, so it cannot show failure rates.';

COMMENT ON TABLE fact_task IS
'One row per piece of work in a work system (Zendesk, Salesforce, Jira), with or without AI. Rework is a separate row whose rework_of_task_id names the original: leave those rows out when counting tasks or rework rates. Periods: measurement_period baseline is before AI; ai_period is after. In the AI period, assignment_group holdout is a comparison group without AI, assigned at random, so comparing ai_supported with holdout in the AI period measures the effect of AI. In the example company that effect is set by the simulation''s settings, so it shows how the measurement works, not what AI does in a real company. Joins: use_case_id to dim_use_case, division_id to dim_division, person_id to dim_person; fact_ai_usage.task_id points here.';
COMMENT ON COLUMN fact_task.complexity IS
'Small, Medium or Large: the size of the piece of work.';
COMMENT ON COLUMN fact_task.needed_rework IS
'True when the work had to be redone. Set on the original task, never on the rework row itself.';
COMMENT ON COLUMN fact_task.rework_of_task_id IS
'Set on a rework row: the task_id of the task being redone. Empty on original work.';
COMMENT ON COLUMN fact_task.quality_score IS
'Quality from 1 to 5. Empty on many rows (rework rows, abandoned and unfinished work): say how many rows had a score.';
COMMENT ON COLUMN fact_task.quality_status IS
'first_time, after_rework, abandoned, value_lost or in_progress. Empty on rework rows.';
COMMENT ON COLUMN fact_task.measurement_period IS
'baseline (before AI) or ai_period. The dates per division are in measurement_period.';
COMMENT ON COLUMN fact_task.assignment_group IS
'ai_supported or holdout (the comparison group without AI), assigned at random in the AI period; not_applicable in the baseline.';
COMMENT ON COLUMN fact_task.ai_was_used IS
'Whether AI was used. Can be false in the ai_supported group: AI was available but not used that time.';
COMMENT ON COLUMN fact_task.hands_on_hours IS
'Hours of a person''s time the work took, not the elapsed time.';

COMMENT ON TABLE fact_ai_work_item IS
'Engineers'' hours building and looking after AI use cases (Jira issues), per week: a cost of AI. Kept apart from fact_task, whose hours are work that AI helped with.';
COMMENT ON TABLE fact_evaluation IS
'Quality evaluations of AI output, such as test scores. Empty so far.';
COMMENT ON TABLE fact_labor IS
'Minutes of work from Sunstone-format labor CSV files (data/sample/labor.csv). The example company''s labor is in fact_timesheet and fact_task instead.';
COMMENT ON TABLE fact_outcome IS
'Business outcomes recorded against a use case. Empty so far: the example company''s outcomes are in fact_sales_deal and fact_customer_subscription.';

-- The organization and its use cases ---------------------------------------------------------

COMMENT ON TABLE dim_division IS
'One row per division (team), such as Customer Support. Every cost, task and outcome belongs to one.';
COMMENT ON TABLE dim_project IS
'One row per project, a body of work inside one division.';
COMMENT ON TABLE dim_person IS
'One row per person whose time is costed: division, job title and loaded hourly rate.';
COMMENT ON TABLE dim_use_case IS
'One row per AI use case: its division, project, AI tool, the unit of work it is valued on (value_unit) and its other savings rule.';
COMMENT ON TABLE dim_ai_workload IS
'One row per AI workload: an AI tool as one use case uses it. name is the tool, such as Support reply assistant; fact_ai_usage.workload_id points here.';
COMMENT ON TABLE dim_business_process IS
'Business processes that use cases belong to. Empty so far.';
COMMENT ON TABLE measurement_period IS
'The baseline and AI periods compared, per division or use case. Dates are start-inclusive and end-exclusive.';
COMMENT ON TABLE ai_value_metric IS
'The registry of AI value metrics Sunstone intends to measure, including those with no data yet.';

-- The example company's operations (synthetic) -----------------------------------------------

COMMENT ON TABLE fact_timesheet IS
'Hours a person worked on a project in a week. Synthetic example-company data.';
COMMENT ON TABLE fact_sales_deal IS
'One row per sales opportunity and how it ended (won, lost or open), with which steps had AI support. Synthetic example-company data.';
COMMENT ON TABLE fact_lead IS
'One row per sales lead and whether it was qualified. Synthetic example-company data.';
COMMENT ON TABLE fact_customer_subscription IS
'One row per customer subscription and its renewal: the retention outcome. Synthetic example-company data.';
COMMENT ON TABLE fact_defect IS
'One row per code defect and whether code review caught it. Synthetic example-company data.';
COMMENT ON TABLE fact_payment_error IS
'One row per payment error and whether invoice checking caught it. Synthetic example-company data.';
COMMENT ON TABLE fact_overtime_contractor_month IS
'Overtime and contractor hours and spend per division and month. Synthetic example-company data.';
COMMENT ON TABLE fact_headcount_plan_month IS
'Planned and actual headcount per division and month. Synthetic example-company data.';
COMMENT ON TABLE fact_ledger_month IS
'The general ledger per division, account category and month: actual against budget. Synthetic example-company data.';
COMMENT ON TABLE ref_agency_price IS
'What an outside agency charges per content asset: the comparison for content drafting. Synthetic example-company data.';

-- Value, risk and decisions ------------------------------------------------------------------

COMMENT ON TABLE fact_value_claim IS
'A claimed value of a use case for a period, with how it was worked out and how far it is realized. Empty so far.';
COMMENT ON TABLE fact_financial_realization IS
'Value that reached the books, such as a booked saving. Empty so far.';
COMMENT ON TABLE fact_risk IS
'Risks of a use case, with likelihood and impact before and after controls. Empty so far.';
COMMENT ON TABLE fact_control_test IS
'Tests of the controls that reduce a risk. Empty so far.';
COMMENT ON TABLE fact_portfolio_decision IS
'Decisions to approve, scale, pause or stop a use case, and why. Empty so far.';
COMMENT ON VIEW v_use_case_operational_summary IS
'Per use case: AI requests, tokens, latency, and labor minutes before and with AI, from fact_ai_usage and fact_labor.';
COMMENT ON VIEW v_use_case_financial_summary IS
'Per use case and currency: total effective cost, financially realized value, expected loss from risks, and the net of the three.';
COMMENT ON VIEW v_evidence_inventory IS
'How many records each use case has per evidence class (OBSERVED, FINANCIAL, BENCHMARK, CALCULATED, MODELED) and domain.';

-- Where the data came from -------------------------------------------------------------------

COMMENT ON TABLE ingestion_batch IS
'One row per file load: the file name, its SHA-256 checksum, its row count and when it was loaded. Facts point here through ingestion_batch_id.';
COMMENT ON TABLE provenance_events IS
'Where data came from and what was done to it: one row per download, file generation, load, transformation or calculation, loaded from data/provenance/events.jsonl by sunstone provenance load. inputs lists the events each step used (data lineage).';
COMMENT ON TABLE schema_migration IS
'Which SQL migration files sunstone db init has applied. Bookkeeping, not business data.';
