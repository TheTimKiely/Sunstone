# AI value explorer: the example company and its dashboard

The AI value explorer (`ai_value_dashboard.py` and `app_pages/`) is Sunstone's dashboard. It
reads only PostgreSQL; see [the dashboard guide](../../../docs/DASHBOARD.md) for its pages.
This folder also holds the value calculations it uses and the generator of the example
company: CSV files for a mock company with 5 divisions, 10 employees (2 per division), 4 projects and ten
AI use cases, two per division. Every column is described in `docs/data_dictionary.md`. The use
cases are defined once in `use_cases.py`, and their value rules are decided in
`docs/decisions/use_cases_and_value_rules.md` at the repository root.

## Timeline

| Period | Months | What happens |
| --- | --- | --- |
| Baseline | November 2025 through April 2026 | No AI support |
| AI period | May 2026 through October 2026 | AI support on about 80% of work; the other 20% is a holdout with no AI |

## The ten use cases

Each division has two AI use cases, and every task type belongs to one of them. The full
definitions, value units and value rules are in `use_cases.py`, and the decisions behind them in
`docs/decisions/use_cases_and_value_rules.md` at the repository root.

| Use case | What AI does | Value unit |
| --- | --- | --- |
| `UC-SUPPORT-01` / `-02` | Drafts ticket replies / prepares onboarding calls | Ticket resolved / onboarding completed |
| `UC-SALES-01` / `-02` | Drafts proposals and quotes / prospect follow-ups | Proposal or quote delivered / follow-up sent |
| `UC-MKT-01` / `-02` | Drafts campaign briefs and content / scores leads | Content asset published / qualified lead passed to Sales |
| `UC-ENG-01` / `-02` | Writes code / reviews code | Code change shipped / code review completed |
| `UC-FIN-01` / `-02` | Checks invoices and expenses / matches reconciliations | Invoice or expense processed correctly / account reconciled correctly |

Which level (great, medium, low or negative) each use case reaches depends on the seed, and is
recorded in `generation_summary.json`.

## The company's files

`sunstone example advance` simulates the company a week at a time (`src/sunstone/company_simulation/`),
assembles the weeks into these files under `data/prepared/synthetic/<time>/`, and loads them
into PostgreSQL (the bill as FOCUS 1.2, through the same
path as a provider's). One generation is kept in `tests/data/example_company/` for the
tests.


| File | One row is |
| --- | --- |
| `divisions.csv`, `projects.csv`, `employees.csv` | One division, project or employee |
| `billing_charges.csv` | One cloud or AI charge, in the FOCUS billing layout |
| `timesheet_entries.csv` | One employee's hours for one week |
| `tasks.csv` | One completed task from Jira, Zendesk or Salesforce |
| `ai_usage_events.csv` | One AI request, linked to a task |
| `sales_deals.csv` | One sales deal |
| `customer_subscriptions.csv` | One customer |
| `overtime_and_contractor_spend.csv` | One division for one month |
| `headcount_plan.csv` | One division for one month |
| `ledger_monthly.csv` | One account category for one division for one month |
| `use_cases.csv` | One AI use case |
| `leads.csv` | One lead; qualified leads become deals |
| `defects.csv` | One defect, linked to the code review that caught or missed it |
| `payment_errors.csv` | One payment error in an invoice or expense report, caught or not |
| `content_agency_prices.csv` | What an outside agency charges for one kind of content asset |
| `generation_summary.json` | The seed used, the drivers drawn and each use case's level |

## Things worth knowing before charting

- Each employee works on one project, so `timesheet_entries.csv` has one row per employee per week.
- Sales and Marketing share one project. Its cloud charges are tagged to Sales, the owning division.
- About 10% of cloud charges have empty `Tags`. The ledger books those untagged charges to Engineering.
- AI usage charges in `billing_charges.csv` equal the summed `usage_cost_usd` in `ai_usage_events.csv` each month.
- Customer Support holds out whole customers, not single tickets, so retention can be compared between groups.
- Other use cases pick holdout tasks at random within each task type and month (20%), so both groups have the same mix of work.
- The three "deal won" use cases (lead qualification, proposals and quotes, follow-ups) each have their own 50% no-AI group per opportunity, drawn independently, so the eight on/off combinations are about equal in size.
- Each use case's adoption rate decides how many AI-supported tasks actually used AI (`ai_was_used`). Holdout tasks never used AI.
- Rework is a separate task row whose `rework_of_task_id` points to the original task. Its cost counts against the original task's month.
- Leads and deals opened in October 2025 were already open when the data starts.
- Lost and open deals name prospects that never appear in `customer_subscriptions.csv`.

## Decisions and assumptions

The use-case prompt left these open. They were decided while building it; the full reasoning is in
`docs/decisions/use_cases_and_value_rules.md` at the repository root.

Decisions agreed before building:

1. **Deal-won no-AI groups.** Lead qualification, proposals and quotes, and follow-ups each hold out
   50% of opportunities, drawn independently. A 20% holdout would leave some of the eight on/off
   combinations too small for a Shapley split.
2. **Shared renewal outcome.** The two Support use cases share one renewal outcome, split equally
   between them.
3. **Value captured uses margin, not revenue.** Retained revenue became retained annual margin
   (`annual_margin_usd`), and extra sales margin is the sum of the deal-won Shapley credits.
4. **Money is float64** in this module, not `Decimal`. It is synthetic data for a mock dashboard,
   and pandas and Plotly work in float64.
5. **Scope.** All work is in `src/workloads/metrics_dashboard/`. The data dictionary lives here in
   `docs/data_dictionary.md`. The copies in `src/workloads/data/` were left untouched.

Assumptions made while building:

- **UC-MKT-01 (content drafting) is always "great".** Its cost without AI is the outside agency
  price in `content_agency_prices.csv`, which is far above in-house cost with AI.
- **Outcome lift** (the change in renewal or win rate) is drawn per use case between −0.04 and
  +0.10, so an outcome value can be negative.
- **The realization rate applies only to labor savings**, not to AI cost. It turns saved hours into
  the value view; the unit economics view counts saved hours at full cost.
- **Deals are labelled by which steps used AI:** `ai_supported` (all three), `holdout` (none) or
  `mixed`. The Value captured panel's holdout comparison uses the Shapley credits, which cover all
  eight combinations.
- **An avoided hire is counted only when Customer Support's realized saved hours average more than
  60 a month**. Above that, its planned third hire is no longer needed.
- **Seat cost split.** An employee's AI seat serves both use cases of their division. It is split
  by AI requests by default, or equally if you choose. Where request counts are missing the equal
  split is used automatically and labelled.
- **Evidence level defaults to 90%.** An outcome value joins the headline only when that share of
  its bootstrap range (2,000 resamples, seed 20261123) is above zero, or is subtracted when it is
  below zero. A likely loss whose range includes zero raises a warning flag instead.
- **Seed search.** Seeds are tried from 20261117 until each level (great, medium, low, negative)
  appears at least twice in different divisions. The committed data uses seed 20261122.

## Where the dashboard's figures come from

The dashboard reads the company's tables from PostgreSQL with
`sunstone.company_tables.read_company_tables`, which renames the database's columns back to
the layout of the files above, so the calculations in `value_calculations.py` and
`ai_value_metrics.py` work unchanged. `tests/test_postgres_company_tables.py` checks that
every figure is identical whether the tables come from the files or from the database.

The bill in the database also holds your real AWS and Google Cloud charges. Each charge's
division comes from its own tags, then from the allocation rules in
`src/sunstone/config/allocation_rules.toml`; charges matching neither are Untagged.

AI means a FOCUS `ServiceCategory` of "AI and Machine Learning", or a service name
containing Amazon Bedrock or Vertex AI. The list is in `src/sunstone/ai_services.py`,
because providers do not use the category consistently: AWS files Bedrock under Other,
and Google Cloud leaves `ServiceCategory` empty.

## Regenerate or change the data

```powershell
sunstone example advance                 # adds the weeks that have ended, assembles, loads
python validate_synthetic_data.py        # checks the latest assembled company, prints each effect
sunstone example load                    # loads the latest assembled company again
```

No use case is given a value level. Each use case's value drivers are drawn at random from the
ranges in `src/sunstone/company_simulation/value_driver_settings.py`, and value follows from
them. The first `sunstone example advance` tries seeds,
starting at `FIRST_RANDOM_SEED`, until each of the four levels (great, medium, low, negative)
appears at least twice in different divisions, then records the seed, the drivers and the
levels in `generation_summary.json`. The same seed and simulation version always produce
the same weeks, and a week once written is never changed.
The data is labelled "Synthetic: effects assigned at random."
