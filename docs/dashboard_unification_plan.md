# Plan: one database, one dashboard, one story

Status: built (2026-11-25), phases 1 to 6. Still open: extending the generator's operations
month by month to the current month (phase 2), so the latest months have operations data as
well as billing data.

## 1. Where things stand

| Problem | Cause |
|---|---|
| Two worlds: "Example company" and "Your cloud accounts" | The AI value explorer reads 17 CSV files for the example company, and PostgreSQL only for real charges. The toggle shows one or the other. |
| Value, impact and net value tabs are empty in the real view | Business data (tasks, labor, deals, renewals) exists only in the CSV files, not in the database. |
| Real AI spend by division is all "Untagged" | None of the 1,456 real charges has tags, and nothing maps a charge to a division. |
| Only one month at a time | The real view takes a single billing month. |
| "I thought we had 6 months of data" | The synthetic company has **12 months** (Nov 2025 to Apr 2026 baseline, May to Oct 2026 with AI) in `src/workloads/metrics_dashboard/data/`. None of it is in the database. Real data is November 2026 only. |
| Two different lists of departments | `divisions.csv` has 5 divisions; `src/sunstone/config/departments.json` has 5 different departments. |

The database already has most of the AI value model (`dim_use_case`, `dim_ai_workload`,
`fact_task`, `fact_labor`, `fact_outcome`, `fact_cost`, `fact_ai_usage`,
`provider_usage_metric`, `fact_value_claim`, ...). What it lacks is the organization
(divisions, projects, people), a way to attribute charges to them, and the synthetic data.

## 2. Principles

1. **PostgreSQL is the only thing the dashboard reads.** Files are inputs to `sunstone` load
   commands, never to the dashboard.
2. **Division is the main lens.** Every charge, usage record, task, labor hour and outcome is
   attributed to a division, project and use case: by tag when it has one, by an allocation
   rule when it does not, and otherwise shown as Untagged, with the untagged share measured.
3. **Time is a range.** Every view takes a start and an end month (default: the latest six
   months with data). Baseline and AI periods are data in the database, not constants in code.
4. **All data is treated as the company's data.** This instance is a working model of one
   company; a real deployment is a separate database instance fed from that company's own
   providers and systems. So the dashboard has no real-versus-synthetic split, filter or label.
5. **Every number can be traced to its source.** Each row records its source system and the
   load that brought it in, and each load links back through the provenance log to the file it
   read and how that file was made: for example, *loaded from this CSV, which was prepared from
   Parquet files downloaded from S3 at 15:50 UTC on 24 November*, or *loaded from this CSV,
   which `sunstone example generate` wrote at 14:00 UTC on 25 November with seed 20261122*.
6. **Each metric is defined once** in `src/sunstone/metrics.py` or a SQL view it uses. The
   dashboard only presents.

## 3. How the synthetic company and the real accounts fit together

**One company.** The synthetic company *is* the organization: its 5 divisions, 4 projects,
people and 10 use cases become the database's reference data, and its operations (tasks,
labor, deals, renewals, finance) are loaded like any other source. Your real cloud billing and
usage are loaded as they arrive and attributed to its divisions and use cases by allocation
rules.

The synthetic history ends in October 2026 and real data starts in November 2026. The generator
will be extended to continue the operations month by month up to the current month, so a date
range always covers both. From November 2026 on, the company's cloud bill is the generated bill
plus your real AWS and Google Cloud bills, so a month's total will not match a provider's
console on its own; the Evidence page shows each source's part.

## 4. Getting division into real data

1. **Allocation rules now.** A new `allocation_rule` table maps real resources to the
   organization:

   | Match | Division | Use case |
   |---|---|---|
   | AWS customer email workload (API Gateway, Lambda, Bedrock Claude, SNS) | Customer Support | UC-SUPPORT-01 Ticket reply drafting |
   | Google Cloud document-triage workload | Customer Support | new UC-SUPPORT-03 Complaint triage |
   | Bedrock experiments (Kimi K3.1) | Engineering | none |
   | Billing export and FinOps tooling (S3 export bucket, Glue, Secrets Manager, CloudShell) | Finance Operations | none: shared platform |

   A view, `v_cost_allocated`, gives every charge its division, project and use case: tag
   first, then rule, then Untagged. Rules change without reloading data.
2. **Tags at the source next.** Tag the workload resources (`division`, `project`,
   `use_case`) and activate them as AWS cost allocation tags and Google Cloud labels, so future
   exports carry them and rules become a fallback.
3. **Coverage as a data-quality figure:** the share of spend that is tagged, rule-allocated or
   untagged, shown on the dashboard.

## 5. Data model changes

| Concept | Table | Filled by |
|---|---|---|
| Organization | new `dim_division`, `dim_project`, `dim_person` (role, loaded hourly rate) | the synthetic company; replaces `departments.json` |
| Use cases and workloads | `dim_use_case` (add division, project, value unit and value rules), `dim_ai_workload` | `use_cases.py`; your real workloads |
| Allocation | new `allocation_rule`; view `v_cost_allocated` | the rules above |
| Billing (all providers) | `fact_cost` | provider downloads; the generated bill as FOCUS rows with tags |
| AI usage per request | `fact_ai_usage` | generated AI usage events; Vertex AI telemetry; the email generator's request log |
| AI usage per hour | `provider_usage_metric` | CloudWatch (Bedrock) |
| Operations | `fact_task`, `fact_labor`, `fact_outcome` | generated tasks, timesheets, deals, renewals, leads, defects, payment errors |
| Division finance per month | `fact_financial_realization` if it fits; otherwise a new `fact_division_finance_month` | generated overtime, contractor spend, headcount plan, ledger |
| Measurement periods | new `measurement_period` (baseline and AI period per division or use case) | the synthetic company's settings |
| Provenance | `source_system` and `ingestion_batch_id` on every fact table (already there); `data/provenance/events.jsonl`, loaded into a `provenance_events` table as `CLAUDE.md` asks | every download, generation and load |

**Provenance for generated data.** `sunstone example generate` records a `file_generation`
event for each file it writes: the generator and its version, the seed, the months covered,
the file's path, row count and SHA-256, and when it ran. The load then records its
`file_load` event linked to that generation event, exactly as a load of a downloaded file
links to its `file_download` event. The provenance log gains this event type and a source
name for generated data alongside `aws` and `gcp`.

## 6. The dashboard: questions first, details beneath

**Sidebar filters, shared by every page:** date range (from and to month), divisions, use
cases, providers. Providers are a filter and a breakdown, never the headline.

| Page | The question it answers | Main views |
|---|---|---|
| **Overview** | Is AI worth it? | AI spend, hours saved, value captured, net value and return per AI dollar for the range; trend by month; by division. A data-trust strip: how current the data is, and how much spend is allocated to a division. |
| **Spend** | What do we spend on AI, where, and is it growing? | By division and month; AI versus other cloud; by use case and service; providers as a breakdown; cost basis (billed, or usage before credits). |
| **Impact** | What is AI changing in the work? | Hours, rework, cycle time and volume by division and use case, against the baseline or the no-AI group. |
| **Value** | What is that worth, and does it beat the cost? | Value captured, outcome value with ranges, net value, unit economics (cost and value per unit) per use case. |
| **Evidence** | Can we trust these numbers? | Data status per source and month; allocation coverage; provenance for any figure, from the table rows to the load, the file and how it was made (downloaded from a provider at a time, or generated at a time with a seed); CloudWatch tokens against billed tokens. |

Every chart title states the cost type, the date range and the providers. Every chart drills
down from division to use case to the underlying records.

## 7. Phases

Each phase ends with tests, a check on the real database, and a commit.

1. **Data model.** Migrations for the organization, allocation rules, measurement periods and
   the `provenance_events` table; extend `dim_use_case`; add the `file_generation` event type.
2. **Synthetic company into the database.** `sunstone example generate` writes the files to
   `data/raw/synthetic/` and records their generation; `sunstone example load` loads them,
   repeatably, recording each load. Extend the generator to the current month.
3. **Allocation.** Rules for your real resources, the `v_cost_allocated` view, coverage
   figures, and a tagging guide.
4. **Reporting layer.** `src/sunstone/reporting.py` returns each page's data for a date range
   and filters. The existing value calculations (`value_calculations.py`, `ai_value_metrics.py`)
   read from the database instead of CSV files; a test checks they give the same results as
   today for the synthetic company.
5. **Dashboard rebuild.** The five pages and shared filters; remove file reading and the
   Example/Real toggle.
6. **Clean-up.** Remove the CSV inputs from the dashboard folder (the generator writes them to
   `data/raw/synthetic/`); retire the Workload Inspector (`src/workloads/dashboard/` and
   `scripts/run_dashboard.bat`); update the README, walkthrough and glossary.

## 8. Decisions

| # | Decision | Outcome |
|---|---|---|
| 1 | One company, or separate datasets | One company |
| 2 | Whose divisions | The synthetic company's 5 divisions; retire `departments.json` |
| 3 | Where the Google Cloud document-triage workload belongs | Customer Support, new use case UC-SUPPORT-03 Complaint triage |
| 4 | Where Bedrock experiments and FinOps tooling belong | Experiments: Engineering, no use case. Tooling: Finance Operations, shared platform |
| 5 | Extend the synthetic operations to the current month | Yes, month by month |
| 6 | Real versus synthetic in the dashboard | No split, filter or label; lineage through provenance instead |
| 7 | The Workload Inspector | Retire it entirely; run-level detail, if needed later, comes through the Evidence page |
