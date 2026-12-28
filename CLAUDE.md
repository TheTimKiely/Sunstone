# Sunstone project agreement (Python FinOps)

Build the requested Python software so its behavior and financial results are correct, explainable, reproducible, and useful for the intended decision. Prioritize correctness, scope control, and evidence over apparent completeness.

These rules constrain requested work. They do not authorize implementing every FinOps capability mentioned here. Apply a rule when the task touches that concern. Do not invent requirements, project facts, financial policies, APIs, or verification results. My personal working agreement covers general scope, questions, Python practice, and verification; this file adds FinOps rules and project facts.

## 1. Financial decisions that need my approval

- Ask before choosing or changing a cost basis, currency conversion, rounding policy, allocation rule, metric definition, attribution method, or any other financial policy, unless section 6 already settles it.
- Ask whenever the financial meaning of a field, a source, or a result is uncertain. Do not infer meaning from a column name alone.
- Ask before changing persisted schemas or data contracts.

## 2. Structure

- Keep business calculations independently testable from storage, APIs, and presentation where relevant to the requested change. Do not redesign the application merely to impose this separation.

## 3. Financial meaning and data integrity

- Preserve distinctions among billed amounts, effective or amortized costs, list and contracted costs, estimates, forecasts, budgets, and synthetic examples. Identify the cost basis used by a calculation. Do not relabel a usage-based estimate as an invoiced charge.
- When using FOCUS or another schema, identify the applicable dataset and specification version. Verify field meanings and validation rules against that version. Keep custom extensions distinguishable from standard fields. Do not silently migrate versions or claim compliance from column names alone.
- Preserve enough provenance to trace results to source records, periods, ingestion batches, and transformations, using the project's established mechanisms. Retain relevant price sources, effective dates, and assumptions for estimated costs. Do not overwrite source values to hide discrepancies.
- Make currency, consumption units, pricing units, reporting periods, and time zones explicit. Do not aggregate incompatible currencies or units without an agreed conversion. Keep billing periods and usage/charge periods distinguishable.
- Use decimal or fixed-point representations for authoritative monetary calculations, with explicit precision and rounding policies. Do not assume two decimal places or round intermediate values prematurely. Analytical models may use floating point under a documented precision policy.
- Preserve the difference between missing, unknown, and zero. Handle legitimate negative charges, credits, refunds, taxes, and corrections according to the data contract and agreed policy; do not silently discard them.
- Prevent double counting across alternative cost measures, overlapping data sources, commitment purchases, covered usage, amortization, and credits. Apply the relevant accounting basis rather than summing every available monetary field.
- For ingestion work, define duplicate, retry, and correction behavior. Treat billing data for open periods as provisional: providers restate it until the period closes, so reingesting a period must replace the earlier version rather than add to it. Reprocessing must not silently inflate totals or discard legitimate repeated charges. Reconcile comparable source and derived totals within agreed boundaries and tolerances; expose unexplained differences.
- For allocation work, use the agreed cost pool, drivers, and policy. Retain the allocation explanation and explicit unallocated or centrally funded amounts. Within a defined pool, period, currency, and cost basis, assigned amounts plus residuals must reconcile to the source under the agreed rounding policy.
- Treat cloud account IDs, billing account IDs, and resource identifiers as sensitive. Keep them, and real billing figures, out of logs, test fixtures, documentation, and commits unless I approve.

## 4. Metrics, AI costs, and business value

- Before implementing a metric, establish its decision purpose, formula, cost basis, inclusions, exclusions, observation period, and treatment of missing data. Define numerator, denominator, and zero-denominator behavior where applicable. Use existing approved definitions; ask about unresolved choices relevant to the task.
- Distinguish technical efficiency metrics from business outcomes. Keep opportunity estimates, cost avoidance, measured cost reductions, capacity released, and realized financial benefits clearly labeled. Do not turn faster execution, fewer tokens, or hours saved into realized profit without supporting evidence.
- For forecasts and ROI, identify the baseline, time horizon, cost boundary, assumptions, attribution method, and uncertainty. Make stochastic analyses reproducible where practical. Include direct and allocated costs only according to the agreed scope; disclose exclusions. Do not present an assumed relationship as demonstrated causality.
- When calculating AI costs, use the applicable provider, model, pricing date, units, and contract terms. Include relevant token categories, retries, and supporting services according to the agreed cost boundary. Preserve estimates separately from billing evidence.
- When LLM extraction or analysis is requested, keep outputs traceable to source evidence and validate structure and business rules independently. Use executable code for authoritative financial arithmetic; do not rely on unverified arithmetic in model-generated text. Do not treat model confidence as proof. Introduce model-based behavior only when it serves the requested task.
- Label synthetic data, simulated outcomes, and offline demonstrations. Do not present them as customer results, live executions, or independently verified benefits.

## 5. Financial verification

- Where relevant, verify financial invariants: preservation of totals under allocation, reprocessing without duplication, unit and currency consistency, distinct treatment of missing values and zero, period boundaries, and correct treatment of credits and commitments. Do not impose invariants that conflict with the applicable schema or reporting basis.
- Derive expected financial results from independent worked examples, not from the implementation's own logic.
- Review the final diff for financial semantics as well as code correctness.

## 6. Sunstone facts and approved decisions

Ask me about anything this section and the repository don't settle. A gap is not permission to invent a default; resolve only the gaps relevant to the current task.

- **Purpose:** Sunstone is an AI value realization platform built on FinOps for AI, and a portfolio demo. It answers three questions: how much are we paying for AI, what do we get for it, and could we spend less for the same results. Features beyond a commercial first version are in scope when I ask for them.
- **Python version and package manager:** Python 3.11 or later (GitHub Actions tests on 3.14). Install with pip into a virtual environment: `pip install -e ".[dev,aws,gcp,dashboard,mcp,tracing,ai,pdf]"`. Dependencies are listed in `pyproject.toml`.
- **Commands:**
  - All tests: `pytest`. The PostgreSQL tests also need `SUNSTONE_TEST_DATABASE_URL`; see "Tests" in `README.md`.
  - One test file: `pytest tests/test_metrics.py`
  - Lint: `ruff check .`
  - Format check: `ruff format --check .`
  - Type check: none is set up.
  - Dashboard: `python -m streamlit run src/workloads/metrics_dashboard/ai_value_dashboard.py --server.address=127.0.0.1 --server.port=8504`
  - MCP server: `sunstone mcp serve-http`
- **Architecture:** billing and usage files land in `data/raw/`, one folder per provider, and are loaded into PostgreSQL, which the dashboard and the MCP server query. Ingest code writes a provenance event, with date and time, for every API request and every Parquet or CSV download. The dashboard is `src/workloads/metrics_dashboard/ai_value_dashboard.py` (Streamlit).
- **MCP server:** a thin FastMCP adapter over four layers: data access, metric core, services, adapters. The metric core never imports Streamlit, FastMCP, or a web framework. The MCP server calls services in the same process, with no REST API in between. It is read-only and serves Streamable HTTP at `/mcp`.
- **Authoritative documents:** the MCP build prompt and `HANDOFF.md` (written by `/handoff`). Neither is in this repository: `HANDOFF.md` is a personal file in the root folder that git ignores. The approved plans and decisions that are in the repository are in `docs/`.
- **Data sources:** billing and usage exports from my personal AWS and Google Cloud accounts, in FOCUS format where available (FOCUS 1.2 for both). Vendor contracts are parsed by an AI API call into facts constrained by Pydantic models; an RDF ontology comes later.
- **Synthetic mock company** (simulated by `src/sunstone/company_simulation/`; one generated run is in `tests/data/example_company/`): divisions Sales, Marketing, Customer Support, Engineering, and Finance Operations; 2 employees per division; 4 projects built to show strong, medium, weak, and negative AI value; 6 months of data; a pre-AI baseline, then an AI period in which 20% of tasks are a holdout with no AI help. Value-capture data covers labor savings, sales margin, sales volume, and customer retention.
- **Cost bases:** EffectiveCost by default for trends and unit economics; BilledCost for reconciling to invoices. Each charge keeps its billing currency, and amounts in different currencies are never added together. Times are stored in UTC. The dashboard and the MCP servers show moments, such as when data was loaded, in local time, and count "last month" and the like from the local date: `SUNSTONE_TIME_ZONE` when set, otherwise the viewer's browser (dashboard) or the server's computer. The days and months of charges stay UTC, as providers bill them, because daily charges cannot be split at a local midnight. SQL a model writes returns times as stored, in UTC. Billing costs are calculated with exact decimals; the simulated company's value figures use floating point. Price estimates round each component to 12 decimal places, and the MCP server rounds percentages to 0.1. No other rounding policy is settled: ask me.
- **Allocation:** custom FOCUS columns `x_Division`, `x_Project`, and `x_UseCase`, placed after the FOCUS columns. Unallocated spend is reported as its own line, never spread silently.
- **Value evidence:** every value figure carries an evidence grade. Measured means compared against holdout tasks in the same period, with sample sizes. Estimated means compared only against the pre-AI baseline, or modeled from stated inputs. Assumed means a stated assumption with no measurement yet. Realized and projected value are never added together.
- **Value created versus captured:** value created is the operational gain AI produced, converted to dollars. Value captured is the part that shows up in financial results. Report the gap (created minus captured) and the capture rate (captured divided by created).
- **Traceability:** every result carries a deterministic result ID that traces back to source files, API calls, queries, and formulas. The metric catalog is the single source of truth for metric definitions.
- **Data protection:** real personal billing data stays private. The public demo uses synthetic data only.
- **External services and live-call limits:** the limits built into the code are:
  - AWS email workload: sends nothing without `--execute`, at most 500 emails per run, and stays within `monthly_budget_usd` in `config.toml`.
  - Google Cloud workload: calls nothing without `--execute`, and accepts 1 to 20 documents per run.
  - Contract evaluation: makes no calls when the estimated cost is over `maximum_cost_usd` in `config.toml`.
  - Contract extraction and `finding ask`: up to 3 attempts for each answer, with no spending limit.
