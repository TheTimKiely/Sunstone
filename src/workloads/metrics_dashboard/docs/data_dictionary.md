# AI value dashboard: data dictionary

The input tables in `data/`, written by `generate_synthetic_data.py`. All of the data is synthetic.
This replaces the earlier draft in `src/workloads/data/`, which described 15 employees and 10
projects; the mock company has 10 employees and 4 projects.

## The mock company

- **5 divisions**, **2 employees** in each, **4 projects**. Sales and Marketing share New Customer
  Acquisition, which Sales owns.
- **Ten use cases**, two per division. Each task type belongs to exactly one use case. The use
  cases and their value rules are defined in `use_cases.py`, and decided in
  `docs/decisions/use_cases_and_value_rules.md` at the repository root.
- **Timeline:** a baseline from November 2025 to April 2026 with no AI, then an AI period from May
  to October 2026.
- **No-AI groups:** in the AI period, part of the work gets no AI support, so it can be compared
  with AI-supported work done in the same months: 20% of tasks within each task type and month, 20%
  of customers for Customer Support, and, separately for each of the three "deal won" use cases,
  50% of opportunities. See `assignment_group` and the `*_assignment_group` columns.
- **Synthetic effects:** each use case's value drivers are drawn at random (see
  `value_driver_settings.py`); the seed and the drivers are in `generation_summary.json`.
- **Dates:** dates are `YYYY-MM-DD`, and times are `YYYY-MM-DD HH:MM:SS`, both in UTC. Money is in
  US dollars.

## Tables

| Group | Table | Pretend source | One row is |
| --- | --- | --- | --- |
| Reference | `use_cases` | This project's decisions | One AI use case |
| Reference | `divisions` | Workday | One division |
| Reference | `projects` | Workday | One project |
| Reference | `employees` | Workday | One employee |
| Cost | `billing_charges` | AWS, Google Cloud and an AI vendor | One cloud or AI charge, in the FOCUS layout |
| Cost | `timesheet_entries` | Workday | One employee's hours for one week |
| Operational | `tasks` | Jira, Zendesk and Salesforce | One task |
| Operational | `ai_usage_events` | The AI vendor's usage log | One AI request |
| Operational | `defects` | Jira | One defect, linked to the code review that caught or missed it |
| Operational | `payment_errors` | NetSuite | One payment error in an invoice or expense report |
| Value capture | `leads` | Salesforce | One lead |
| Value capture | `sales_deals` | Salesforce | One sales deal |
| Value capture | `content_agency_prices` | Agency rate cards | One kind of content asset |
| Value capture | `customer_subscriptions` | Chargebee | One customer |
| Value capture | `overtime_and_contractor_spend` | Workday | One division for one month |
| Value capture | `headcount_plan` | Workday | One division for one month |
| Value capture | `ledger_monthly` | NetSuite | One account category for one division for one month |

## `use_cases` (10 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `use_case_id` | Unique code | `UC-SUPPORT-01` |
| `name` | What AI does, in a few words | Ticket reply drafting |
| `division` | The division ID that runs the use case | `DIV-SUPPORT` |
| `project` | The project ID it belongs to | `PRJ-SUPPORT-01` |
| `ai_tool` | The AI assistant used. Both use cases in a division use the same assistant, so each employee's seat is shared by two use cases. | Support reply assistant |
| `value_unit` | What one unit of output is | Ticket resolved |
| `other_savings` | Money the use case saves directly, apart from staff time, against its comparison group: `payment_errors_caught` (invoice and expense checking), `rework_avoided` (defects caught in code review) or `none` | `none` |
| `outcome_metric` | The business outcome compared with the no-AI group, if any: `renewal_rate`, `win_rate` or `lead_to_won_deal_rate` | `renewal_rate` |
| `outcome_margin_source` | The table and column that give the margin per outcome | `customer_subscriptions.annual_margin_usd` |
| `outcome_credit_group` | Use cases that share one outcome: `customer_renewal` (split equally) or `deal_won` (split by Shapley values) | `customer_renewal` |
| `realization_rate` | The share of hours saved with AI that the simulated company turns into less overtime, fewer contractor hours and hires it does not need: what the dashboard's cash saved (question 4) should find. Drawn at random by the generator, and not read by the dashboard; a real company would not know it. | 0.57 |

## `divisions` (5 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `division_id` | Unique code | `DIV-SALES` |
| `division_name` | Display name | Sales |
| `work_system` | Where the division's tasks are recorded | Salesforce |
| `primary_value_type` | The kind of value the division is expected to show | Sales volume and margin |

## `projects` (4 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `project_id` | Unique code | `PRJ-SUPPORT-01` |
| `project_name` | Display name | Support Desk |
| `division_id` | The division that owns the project | `DIV-SUPPORT` |

## `employees` (10 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `employee_id` | Unique code | `EMP-005` |
| `employee_name` | A made-up name | Renee Castellano |
| `division_id` | The employee's division | `DIV-SUPPORT` |
| `job_title` | Role | Support Specialist |
| `loaded_hourly_rate_usd` | Hourly cost including salary, benefits and overhead | 47.00 |
| `ai_seat_start_date` | First day with an AI assistant seat | 2026-05-01 |

## `billing_charges` (about 10,000 rows)

Cloud and AI charges in the FOCUS layout (FinOps Open Cost and Usage Specification). Column names
keep the FOCUS spelling, so the data looks like a real export.

| Column | Meaning | Example |
| --- | --- | --- |
| `ChargePeriodStart`, `ChargePeriodEnd` | The day or month the charge covers; end is exclusive | 2026-06-14T00:00:00Z |
| `BillingPeriodStart` | First day of the invoice month | 2026-06-01T00:00:00Z |
| `ServiceProviderName` | The seller | AWS |
| `ServiceCategory` | Broad type of service | AI and Machine Learning |
| `ServiceName` | The specific service | AI Assistant Seats |
| `ChargeCategory` | `Usage`, or `Purchase` for seats | Purchase |
| `ChargeDescription` | Plain description | AI assistant seat, monthly |
| `ConsumedQuantity`, `ConsumedUnit` | Amount used and its unit | 1, Seats |
| `BilledCost` | Amount on the invoice | 40.00 |
| `EffectiveCost` | Cost after discounts and spread commitments; equal to billed cost here | 40.00 |
| `BillingCurrency` | Currency | USD |
| `Tags` | JSON labels: division, project, and employee on seat charges. About 10% of cloud charges are untagged. | `{"division":"DIV-ENG","project":"PRJ-ENG-01"}` |

AI usage charges for a month equal the summed `usage_cost_usd` of that month's `ai_usage_events`.
AI seats are $40 per employee per month, or $60 in Engineering, from May 2026.

## `timesheet_entries` (520 rows)

One row per employee per week. Each employee works on one project.

| Column | Meaning | Example |
| --- | --- | --- |
| `timesheet_entry_id` | Unique code | `TS-000412` |
| `employee_id` | Who worked | `EMP-007` |
| `project_id` | The project | `PRJ-ENG-01` |
| `week_start_date` | The Monday that starts the week | 2026-06-15 |
| `hours_worked` | Regular hours that week | 38.5 |

## `tasks` (about 7,700 rows)

One row per task, from all three work systems. A rework record is a row of its own: its
`rework_of_task_id` points to the original task, it belongs to the original's use case, group and
measurement period, and its cost counts against the original task's month.

| Column | Meaning | Example |
| --- | --- | --- |
| `task_id` | Unique code | `TASK-003187` |
| `source_system` | Jira, Zendesk or Salesforce | Zendesk |
| `source_record_id` | The task's own ID in that system | `ZD-482` |
| `division_id`, `project_id`, `employee_id` | Who did the work, and for which project | `DIV-SUPPORT` |
| `task_type` | The kind of work | Billing question |
| `use_case_id` | The use case the task type belongs to | `UC-SUPPORT-01` |
| `complexity` | Small, Medium or Large | Medium |
| `created_at`, `completed_at` | When the task was opened and finished | 2026-06-15 09:12:00 |
| `hands_on_hours` | Time the employee actively spent | 0.45 |
| `needed_rework` | Whether the task was sent back for rework | False |
| `quality_score` | 1 to 5 where rated, otherwise empty | 4 |
| `measurement_period` | `baseline` or `ai_period` | `ai_period` |
| `assignment_group` | `ai_supported` or `holdout` (the no-AI group) in the AI period; `not_applicable` in the baseline | `holdout` |
| `ai_was_used` | Whether AI was actually used. The plan and what happened can differ. | False |
| `customer_id`, `deal_id`, `lead_id` | The customer, deal or lead served, when there is one | `CUST-0231` |
| `quality_status` | `first_time` (met the quality bar first time), `after_rework` (met it after rework), `abandoned` (no unit produced, including a lead that did not qualify) or `value_lost` (a task on a lost deal, or a Support task for a customer who later cancelled). Only the first two count as units. Empty on rework records. | `first_time` |
| `rework_of_task_id` | On a rework record, the original task it fixes | `TASK-003101` |
| `ai_request_count` | AI requests the task made, including regenerated output. 0 when AI was not used; empty only when unknown. | 3 |
| `shipped_at` | When a bug fix or new feature shipped; empty for other tasks and abandoned work | 2026-06-20 10:15:00 |

Measures: hands-on time per task, cycle time (`completed_at` minus `created_at`), throughput, and
rework rate.

## `ai_usage_events` (about 7,300 rows)

One row per AI request, linked to its task. It is the only link between the AI bill and the work.

| Column | Meaning | Example |
| --- | --- | --- |
| `usage_event_id` | Unique code | `USE-0004821` |
| `task_id` | The task the request served | `TASK-003187` |
| `employee_id` | Who made the request | `EMP-005` |
| `event_timestamp` | When | 2026-06-15 10:02:00 |
| `ai_tool_name` | The assistant used | Support reply assistant |
| `model_name` | Large model or Small model | Small model |
| `input_tokens`, `output_tokens` | Tokens sent and received | 4200, 850 |
| `usage_cost_usd` | Cost of this request | 0.0024 |

## `sales_deals` (about 400 rows)

Every deal comes from a qualified lead.

| Column | Meaning | Example |
| --- | --- | --- |
| `deal_id` | Unique code | `DEAL-0114` |
| `customer_id` | The prospect, who becomes a customer if the deal is won | `CUST-0514` |
| `employee_id` | The salesperson | `EMP-002` |
| `project_id` | New Customer Acquisition | `PRJ-SALES-01` |
| `created_date`, `close_date` | Opened, and won or lost; empty while open | 2026-06-28 |
| `deal_outcome` | Won, Lost or Open | Won |
| `list_price_usd`, `discount_percent`, `deal_amount_usd` | Price before and after discount | 42000 |
| `cost_to_deliver_usd` | Expected cost of delivering what was sold | 15500 |
| `deal_margin_usd` | Deal amount minus cost to deliver: the margin a won deal brings | 26500 |
| `lead_id` | The lead the deal came from | `LEAD-00412` |
| `measurement_period` | `baseline` or `ai_period` | `ai_period` |
| `lead_qualification_assignment_group` | Whether lead qualification (`UC-MKT-02`) had AI for this opportunity | `holdout` |
| `proposal_and_quote_assignment_group` | Whether proposals and quotes (`UC-SALES-01`) had AI | `ai_supported` |
| `follow_up_assignment_group` | Whether follow-ups (`UC-SALES-02`) had AI | `ai_supported` |
| `assignment_group` | `ai_supported` when all three had AI, `holdout` when none did, `mixed` otherwise; `not_applicable` in the baseline | `mixed` |

## `customer_subscriptions` (about 520 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `customer_id` | Unique code | `CUST-0231` |
| `subscription_start_date` | First subscribed | 2024-09-01 |
| `monthly_recurring_revenue_usd` | What the customer pays each month | 850 |
| `renewal_date` | When the contract comes up for renewal | 2026-09-01 |
| `renewal_outcome` | Renewed, Cancelled or Pending | Renewed |
| `cancellation_date`, `cancellation_reason` | When and why the customer left; empty otherwise | Budget cut |
| `assignment_group` | Whether all of the customer's support was `ai_supported` or `holdout` | `ai_supported` |
| `annual_margin_usd` | Twelve months of revenue less the 36% cost of sales: the margin of keeping the customer a year | 6528 |

## `overtime_and_contractor_spend` (60 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-06-01, `DIV-FINOPS` |
| `overtime_hours`, `overtime_cost_usd` | Hours beyond the normal week, and their cost (1.5 times the loaded rate) | 42, 3900 |
| `contractor_hours`, `contractor_cost_usd` | Hours bought from contractors, and their cost | 80, 9600 |

In the AI period, the hours AI saved that became money (saved hours times the use case's
realization rate) reduce overtime first, then contractor hours; extra hours add overtime.

## `headcount_plan` (60 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-08-01, `DIV-SUPPORT` |
| `planned_headcount`, `actual_headcount` | Employees the budget assumed, and actually on staff | 3, 2 |
| `planned_hire_annual_cost_usd` | Yearly loaded cost of a planned extra hire | 95000 |

An avoided hire is a month where planned headcount is above actual headcount. The budget plans a
third Customer Support hire from July 2026; it is avoided only if Support's realized saved hours
average at least 60 a month in the AI period.

## `ledger_monthly` (about 260 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-06-01, `DIV-SALES` |
| `account_category` | Revenue, cost of sales, labor expense, contractor expense, cloud and AI expense, or other operating expense | Revenue |
| `actual_amount_usd`, `budget_amount_usd` | Recorded, and budgeted | 184000 |

Revenue and cost of sales appear under Sales only. Untagged cloud charges are booked to
Engineering.

## `leads` (about 580 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `lead_id` | Unique code | `LEAD-00412` |
| `created_at` | When the lead came in | 2026-06-02 10:20:00 |
| `qualification_task_id` | The lead qualification task; empty for leads from before the data starts | `TASK-004301` |
| `was_qualified` | Whether the lead was qualified and passed to Sales | True |
| `deal_id` | The deal a qualified lead became | `DEAL-0233` |
| `lead_qualification_assignment_group` | Whether lead qualification had AI | `holdout` |
| `measurement_period` | `baseline` or `ai_period` | `ai_period` |

## `content_agency_prices` (2 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `asset_type` | Campaign brief or Content piece | Content piece |
| `agency_price_usd` | What an outside agency charges for one asset | 1200 |
| `price_basis` | Where the price comes from | Typical outside agency price for one asset |

## `defects` (about 100 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `defect_id` | Unique code | `DEF-00042` |
| `code_review_task_id` | The code review that caught or missed the defect | `TASK-005120` |
| `was_caught_in_review` | True if the review caught it | True |
| `rework_hours_if_not_caught` | Hours it would take to fix after release | 6.2 |
| `found_at` | When it was found: at the review if caught, otherwise 5 to 30 days later | 2026-07-14 11:00:00 |

## `payment_errors` (about 70 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `payment_error_id` | Unique code | `PAY-00017` |
| `task_id` | The invoice or expense report check | `TASK-002210` |
| `error_amount_usd` | The amount that would have been paid wrongly | 612.40 |
| `was_caught` | True if the check caught it | False |
| `found_at` | When it was found | 2026-08-30 15:00:00 |

## `generation_summary.json`

Not a table: what the generator's seed search found. It holds the label "Synthetic: effects
assigned at random.", the seed used and every seed tried, the use case that improves over the six
months and the one that declines, and for each use case its drawn drivers (including review minutes
per unit), its headline return per dollar of AI cost, and its level.

## How the tables join

| Link | Joins |
| --- | --- |
| `task_id` | `ai_usage_events` to `tasks`; a rework record's `rework_of_task_id` to its original task |
| `use_case_id` | `tasks` to `use_cases` |
| `customer_id`, `deal_id`, `lead_id` | `tasks` to `customer_subscriptions`, `sales_deals` and `leads`; `sales_deals` to `leads` |
| `code_review_task_id`, `task_id` | `defects` and `payment_errors` to the task that caught or missed them |
| `division_id`, `project_id`, `employee_id` | Every other table, directly or through `Tags` |
| Dates | Monthly tables line up on `month_start_date`; tasks use `completed_at` |
