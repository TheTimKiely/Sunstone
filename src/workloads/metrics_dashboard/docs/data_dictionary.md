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
- **No-AI groups:** in the AI period, a share of the work gets no AI support, so it can be compared
  with AI-supported work done in the same months. See `assignment_group` on each table.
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
| Value capture | `sales_deals` | Salesforce | One sales deal |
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
| `headline_value_rule` | How the headline value per unit is measured: `cost_avoided`, `agency_price`, `cost_avoided_at_contractor_rate`, `rework_cost_of_caught_defects` or `cost_avoided_plus_payment_errors_caught` | `cost_avoided` |
| `outcome_metric` | The business outcome compared with the no-AI group, if any: `renewal_rate`, `win_rate` or `lead_to_won_deal_rate` | `renewal_rate` |
| `outcome_margin_source` | The table and column that give the margin per outcome | `customer_subscriptions.annual_margin_usd` |
| `outcome_credit_group` | Use cases that share one outcome: `customer_renewal` (split equally) or `deal_won` (split by Shapley values) | `customer_renewal` |
| `evidence_level` | The share of the outcome value's likely range that must clear zero before it changes the headline | 0.9 |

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

## `tasks` (about 7,000 rows)

One row per task, from all three work systems.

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
| `customer_id`, `deal_id` | The customer or deal served, when there is one | `CUST-0231` |
| `quality_status` | `first_time` (met the quality bar first time), `after_rework` (met it after rework), `abandoned` or `value_lost` (the customer left or the deal was lost). Only the first two count as units of value. | `first_time` |
| `rework_of_task_id` | On a rework record, the original task it fixes | `TASK-003101` |
| `ai_request_count` | AI requests the task made. 0 when AI was not used; empty only when unknown. | 3 |

Measures: hands-on time per task, cycle time (`completed_at` minus `created_at`), throughput, and
rework rate.

## `ai_usage_events` (about 8,400 rows)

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

## `sales_deals` (about 390 rows)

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
| `measurement_period` | `baseline` or `ai_period` | `ai_period` |
| `assignment_group` | `ai_supported`, `holdout` or `not_applicable` | `ai_supported` |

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

## `overtime_and_contractor_spend` (60 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-06-01, `DIV-FINOPS` |
| `overtime_hours`, `overtime_cost_usd` | Hours beyond the normal week, and their cost (1.5 times the loaded rate) | 42, 3900 |
| `contractor_hours`, `contractor_cost_usd` | Hours bought from contractors, and their cost | 80, 9600 |

## `headcount_plan` (60 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-08-01, `DIV-SUPPORT` |
| `planned_headcount`, `actual_headcount` | Employees the budget assumed, and actually on staff | 3, 2 |
| `planned_hire_annual_cost_usd` | Yearly loaded cost of a planned extra hire | 95000 |

An avoided hire is a month where planned headcount is above actual headcount.

## `ledger_monthly` (about 260 rows)

| Column | Meaning | Example |
| --- | --- | --- |
| `month_start_date`, `division_id` | The month and division | 2026-06-01, `DIV-SALES` |
| `account_category` | Revenue, cost of sales, labor expense, contractor expense, cloud and AI expense, or other operating expense | Revenue |
| `actual_amount_usd`, `budget_amount_usd` | Recorded, and budgeted | 184000 |

Revenue and cost of sales appear under Sales only. Untagged cloud charges are booked to
Engineering.

## How the tables join

| Link | Joins |
| --- | --- |
| `task_id` | `ai_usage_events` to `tasks`; a rework record's `rework_of_task_id` to its original task |
| `use_case_id` | `tasks` to `use_cases` |
| `customer_id`, `deal_id` | `tasks` to `customer_subscriptions` and `sales_deals` |
| `division_id`, `project_id`, `employee_id` | Every other table, directly or through `Tags` |
| Dates | Monthly tables line up on `month_start_date`; tasks use `completed_at` |
