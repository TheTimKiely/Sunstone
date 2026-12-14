# AI Value Dashboard: Input Data Dictionary

Nov 17, 2026 · @Tim

## Overview

This dictionary defines the 12 input tables the dashboard needs, in four groups: reference, cost, operational and value capture.

**The mock company.** It has 5 divisions. Each division has 3 employees and 2 projects, so there are 15 employees and 10 projects in total.

**The timeline.** The data covers twelve months, split into two halves.

| Period | Months | What happens |
| --- | --- | --- |
| Baseline | November 2025 through April 2026 | No AI support on any task |
| AI period | May 2026 through October 2026 | AI support on 80% of tasks |

**The holdout.** During the AI period, 20% of tasks are picked at random to get no AI support. These holdout tasks happen in the same months as the AI-supported tasks, which makes them the fair comparison. The baseline shows before versus after. The holdout shows with versus without.

**The shared keys.** Each table carries a date, plus as many of three identifiers as its source system can supply: division, project and employee. Those keys let cost, work and financial results line up on one chart.

| Group | Table | Pretend source system | One row is |
| --- | --- | --- | --- |
| Reference | `divisions` | Workday (HR and payroll) | One division |
| Reference | `projects` | Workday | One project |
| Reference | `employees` | Workday | One employee |
| Cost | `billing_charges` | AWS, Google Cloud and an AI vendor | One charge for one day |
| Cost | `timesheet_entries` | Workday | One employee's hours on one project for one week |
| Operational | `tasks` | Jira, Zendesk and Salesforce | One completed task |
| Operational | `ai_usage_events` | The AI vendor's usage log | One AI request |
| Value capture | `ledger_monthly` | NetSuite (accounting ledger) | One account category for one division for one month |
| Value capture | `sales_deals` | Salesforce (customer and deal tracking) | One sales deal |
| Value capture | `customer_subscriptions` | Chargebee (subscription billing) | One customer |
| Value capture | `overtime_and_contractor_spend` | Workday | One division for one month |
| Value capture | `headcount_plan` | Workday hiring plan | One division for one month |

## Reference tables

Three small tables from Workday (the pretend HR and payroll system) give every other table its division, project and employee identifiers.

### `divisions` (5 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `division_id` | Text | Short unique code for the division | `DIV-SALES` |
| `division_name` | Text | Display name | Sales |
| `work_system` | Text | The system where this division's tasks are recorded | Salesforce |
| `primary_value_type` | Text | The kind of financial value this division is expected to show | Sales volume and margin |

The five divisions and what each one contributes:

| Division | Where its work is recorded | Kind of value it can show |
| --- | --- | --- |
| Sales | Salesforce (customer and deal tracking) | Sales volume and margin |
| Marketing | Salesforce (campaigns and leads) | Sales volume, lower agency spend |
| Customer Support | Zendesk (support tickets) | Customer retention, labor savings |
| Engineering | Jira (work tickets) | Labor savings, lower contractor spend |
| Finance Operations | Jira (internal request tickets) | Labor savings, less overtime |

### `projects` (10 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `project_id` | Text | Short unique code for the project | `PRJ-SUPPORT-01` |
| `project_name` | Text | Display name | Support Desk |
| `division_id` | Text | The division that owns the project | `DIV-SUPPORT` |

The project names below are placeholders, so rename them freely.

| Division | First project | Second project |
| --- | --- | --- |
| Sales | New Customer Acquisition | Existing Customer Expansion |
| Marketing | Demand Generation Campaigns | Website and Content |
| Customer Support | Support Desk | Customer Onboarding |
| Engineering | Customer Portal Rebuild | Platform Reliability |
| Finance Operations | Month-End Close | Vendor Invoice Processing |

### `employees` (15 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `employee_id` | Text | Short unique code for the employee | `EMP-007` |
| `employee_name` | Text | A made-up name | Dana Whitfield |
| `division_id` | Text | The division the employee works in | `DIV-SUPPORT` |
| `job_title` | Text | Role in the division | Support Specialist |
| `loaded_hourly_rate_usd` | Number | Hourly cost of the employee, including salary, benefits and overhead | 62.50 |
| `ai_seat_start_date` | Date | First day the employee had an AI assistant licence | 2026-05-01 |

## Cost inputs: cloud and AI bills

All cloud and AI charges sit in one table, `billing_charges`, laid out in the FOCUS format. FOCUS (the FinOps Open Cost and Usage Specification) is an open standard that gives bills from different vendors the same column names. The column names below keep the FOCUS spelling, so the mock data matches real exports.

### Three pretend sources

| Source | What it bills | When charges appear |
| --- | --- | --- |
| AWS | Cloud infrastructure: servers, storage and databases | Daily, all twelve months |
| Google Cloud | Data warehouse and analytics | Daily, all twelve months |
| An AI vendor | AI model requests, billed per token (a token is a small chunk of text the model reads or writes) | Daily, AI period only |
| The same AI vendor | AI assistant seats, billed per employee per month | Monthly, AI period only |

### `billing_charges` columns

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `ChargePeriodStart` | Date and time | Start of the day the charge covers | 2026-06-14 00:00 |
| `ChargePeriodEnd` | Date and time | End of that day | 2026-06-15 00:00 |
| `BillingPeriodStart` | Date and time | First day of the invoice month | 2026-06-01 00:00 |
| `ServiceProviderName` | Text | The company that sold the service | AWS |
| `ServiceCategory` | Text | Broad type of service | AI and Machine Learning |
| `ServiceName` | Text | The specific service | Amazon EC2 |
| `ChargeCategory` | Text | Whether the charge is for usage or for a purchase such as a seat | Usage |
| `ChargeDescription` | Text | Plain description of the charge | Output tokens, large model |
| `ConsumedQuantity` | Number | Amount used | 1250000 |
| `ConsumedUnit` | Text | Unit of that amount | Tokens |
| `BilledCost` | Number | Amount on the invoice | 18.75 |
| `EffectiveCost` | Number | Cost after discounts and prepaid commitments are spread across the charges they cover | 18.75 |
| `BillingCurrency` | Text | Currency of the costs | USD |
| `Tags` | Key and value pairs | Labels that assign the charge to a division, project or employee | `{"division":"DIV-ENG","project":"PRJ-ENG-01"}` |

The provider column is named `ServiceProviderName` from FOCUS version 1.3 onward, and the older `ProviderName` is removed in version 1.4 ([FinOps Foundation release note](https://www.finops.org/?p=25545)). Exports still on version 1.2 or earlier use `ProviderName`, so check which name your real files carry.

### Rules for the mock data

- Tag about 90% of cloud charges with a division and a project. Leave about 10% untagged, so the dashboard has shared costs to allocate.
- Tag each AI seat charge with the employee who holds the seat.
- Start all AI vendor charges in May 2026, the first month of the AI period.
- Make each month's AI usage charges equal the summed cost in the `ai_usage_events` table for that month.

## Cost inputs: labor

Labor cost comes from two Workday tables: the `employees` table above, which holds each person's hourly cost, and a weekly timesheet table, which holds their hours by project.

### `timesheet_entries` (1,560 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `timesheet_entry_id` | Text | Unique code for the entry | `TS-000412` |
| `employee_id` | Text | Who worked the hours | `EMP-007` |
| `project_id` | Text | The project the hours were spent on | `PRJ-SUPPORT-01` |
| `week_start_date` | Date | The Monday that starts the week | 2026-06-15 |
| `hours_worked` | Number | Regular hours on that project that week | 24.0 |

Each employee logs one entry per project per week, and splits time across the two projects in their division. The row count is 15 employees times 2 projects times 52 weeks.

### How labor cost is calculated

Labor cost for an entry is `hours_worked` multiplied by the employee's `loaded_hourly_rate_usd`. Because each entry names a project, and each project belongs to a division, the same figure rolls up to either level.

Overtime and contractor hours are kept out of this table. They live in `overtime_and_contractor_spend`, in the value capture group, because a drop in them is one of the ways labor savings show up.

## Operational inputs: tasks

Work from all three operational systems lands in one table, `tasks`, with one row per completed task. A single shape lets every division be charted the same way.

### What counts as a task in each system

| Source system | Division | Example task types |
| --- | --- | --- |
| Jira (work tickets) | Engineering | Bug fix, new feature, code review |
| Jira (internal request tickets) | Finance Operations | Invoice processed, account reconciliation, expense report review |
| Zendesk (support tickets) | Customer Support | Billing question, technical issue, onboarding call |
| Salesforce (deal tracking) | Sales | Proposal drafted, price quote, customer follow-up |
| Salesforce (campaigns and leads) | Marketing | Campaign brief, content piece, lead qualification |

### `tasks` columns (about 5,400 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `task_id` | Text | Unique code for the task across all systems | `TASK-003187` |
| `source_system` | Text | Jira, Zendesk or Salesforce | Jira |
| `source_record_id` | Text | The task's own identifier inside that system | `ENG-482` |
| `division_id` | Text | The division that did the work | `DIV-ENG` |
| `project_id` | Text | The project the task belongs to | `PRJ-ENG-01` |
| `employee_id` | Text | Who completed the task | `EMP-010` |
| `task_type` | Text | The kind of work | Bug fix |
| `complexity` | Text | Small, medium or large | Medium |
| `created_at` | Date and time | When the task was opened | 2026-06-15 09:12 |
| `completed_at` | Date and time | When the task was finished | 2026-06-16 14:40 |
| `hands_on_hours` | Number | Time the employee actively spent on the task | 3.5 |
| `needed_rework` | True or false | Whether the task was reopened or sent back for revision | false |
| `quality_score` | Number from 1 to 5, may be empty | Customer satisfaction rating for support tasks, reviewer rating for other tasks | 4 |
| `measurement_period` | Text | `baseline` (before AI) or `ai_period` | `ai_period` |
| `assignment_group` | Text | `ai_supported` or `holdout` in the AI period, `not_applicable` in the baseline | `holdout` |
| `ai_was_used` | True or false | Whether AI was actually used on the task | false |
| `customer_id` | Text, may be empty | The customer the task served, when there is one | `CUST-0231` |
| `deal_id` | Text, may be empty | The sales deal the task supported, when there is one | `DEAL-0114` |

### Measures this table supports

- **Hands-on time per task:** read directly from `hands_on_hours`.
- **Cycle time:** `completed_at` minus `created_at`.
- **Throughput:** tasks completed per employee per month.
- **Rework rate:** the share of tasks where `needed_rework` is true.

### Task counts by group

The total assumes about 30 tasks per employee per month: 15 employees times 30 tasks times 12 months.

| Group | Tasks |
| --- | --- |
| Baseline (November 2025 through April 2026) | 2,700 |
| AI period, AI-supported (80%) | 2,160 |
| AI period, holdout (20%) | 540 |

### Rules for the mock data

- Give each AI-period task a one-in-five chance of landing in the holdout, at random, within each division.
- Keep the mix of task types and complexity the same in the AI-supported and holdout groups.
- Record `assignment_group` and `ai_was_used` separately. Assignment is the plan and usage is what happened, and people do not always follow the plan.

## AI usage log

The `ai_usage_events` table records one row per AI request and names the task that request served. It is the only link between the AI bill and individual tasks, so it is what makes cost per task possible.

The pretend source is the AI vendor's usage log, which lists every request with its size and cost.

### `ai_usage_events` columns (about 6,500 rows)

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `usage_event_id` | Text | Unique code for the request | `USE-0004821` |
| `task_id` | Text | The task the request was made for | `TASK-003187` |
| `employee_id` | Text | Who made the request | `EMP-010` |
| `event_timestamp` | Date and time | When the request was made | 2026-06-15 10:02 |
| `ai_tool_name` | Text | The tool the employee used | Coding assistant |
| `model_name` | Text | The AI model that answered | Large model |
| `input_tokens` | Number | Tokens (small chunks of text) sent to the model | 4200 |
| `output_tokens` | Number | Tokens the model wrote back | 850 |
| `usage_cost_usd` | Number | Cost of this one request | 0.034 |

### Rules for the mock data

- Create events only for tasks where `ai_was_used` is true. Holdout tasks and baseline tasks have none.
- Assume about 3 requests per AI-supported task, which gives roughly 6,500 rows from 2,160 tasks.
- Make each month's summed `usage_cost_usd` match the AI usage charges in `billing_charges` for the same month.

## Value capture inputs

Five finance tables record whether faster work turned into money. Tasks finishing sooner is an operational result. Value is captured only when overtime falls, a hire is avoided, sales rise or customers stay, and that shows up in finance systems.

### Which table proves which kind of value

| Value type | What must be visible in the data | Table |
| --- | --- | --- |
| Labor savings | Less overtime, lower contractor spend, or a planned hire that was not needed | `overtime_and_contractor_spend`, `headcount_plan` |
| Sales volume | More revenue from won deals | `sales_deals` |
| Sales margin | Smaller discounts, or a lower cost to deliver what was sold | `sales_deals` |
| Customer retention | A higher share of customers renewing | `customer_subscriptions` |
| Confirmation of all four | The same change visible in the company accounts | `ledger_monthly` |

### `ledger_monthly` (about 260 rows)

The pretend source is NetSuite, the accounting ledger. One row is one account category for one division for one month.

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `month_start_date` | Date | First day of the month | 2026-06-01 |
| `division_id` | Text | The division the amount belongs to | `DIV-SALES` |
| `account_category` | Text | Revenue, cost of sales, labor expense, contractor expense, cloud and AI expense, or other operating expense | Revenue |
| `actual_amount_usd` | Number | What was actually recorded | 184000 |
| `budget_amount_usd` | Number | What the annual budget planned for that month | 175000 |

Revenue and cost of sales appear under the Sales division only. The other four divisions carry expense rows. Gross margin is revenue minus cost of sales.

### `sales_deals` (about 240 rows)

The pretend source is Salesforce. One row is one sales deal, at about 20 deals a month.

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `deal_id` | Text | Unique code for the deal | `DEAL-0114` |
| `customer_id` | Text | The customer the deal is with | `CUST-0231` |
| `employee_id` | Text | The salesperson who owns the deal | `EMP-002` |
| `project_id` | Text | New Customer Acquisition or Existing Customer Expansion | `PRJ-SALES-01` |
| `created_date` | Date | When the deal was opened | 2026-05-20 |
| `close_date` | Date | When the deal was won or lost | 2026-06-28 |
| `deal_outcome` | Text | Won, lost or open | Won |
| `list_price_usd` | Number | Price before any discount | 48000 |
| `discount_percent` | Number | Discount given to the customer | 12.5 |
| `deal_amount_usd` | Number | Price after the discount | 42000 |
| `cost_to_deliver_usd` | Number | Expected cost of delivering what was sold | 15500 |
| `measurement_period` | Text | `baseline` or `ai_period` | `ai_period` |
| `assignment_group` | Text | `ai_supported`, `holdout` or `not_applicable` | `ai_supported` |

- **Sales volume:** the sum of `deal_amount_usd` for won deals.
- **Win rate:** won deals divided by won plus lost deals.
- **Deal margin:** `deal_amount_usd` minus `cost_to_deliver_usd`, divided by `deal_amount_usd`.

### `customer_subscriptions` (about 400 rows)

The pretend source is Chargebee, a subscription billing system. One row is one customer.

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `customer_id` | Text | Unique code for the customer | `CUST-0231` |
| `subscription_start_date` | Date | When the customer first subscribed | 2024-09-01 |
| `monthly_recurring_revenue_usd` | Number | What the customer pays each month | 3500 |
| `renewal_date` | Date | When the contract comes up for renewal | 2026-09-01 |
| `renewal_outcome` | Text | Renewed, cancelled or pending | Renewed |
| `cancellation_date` | Date, may be empty | When the customer left | 2026-09-01 |
| `cancellation_reason` | Text, may be empty | Why the customer left | Switched to a competitor |
| `assignment_group` | Text | Whether the customer's support was `ai_supported` or `holdout` | `ai_supported` |

Retention rate is renewed customers divided by renewed plus cancelled customers, among those whose `renewal_date` fell in the period.

### `overtime_and_contractor_spend` (60 rows)

The pretend source is Workday payroll. One row is one division for one month.

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `month_start_date` | Date | First day of the month | 2026-06-01 |
| `division_id` | Text | The division | `DIV-FINOPS` |
| `overtime_hours` | Number | Hours worked beyond the normal week | 42 |
| `overtime_cost_usd` | Number | What those hours cost | 3900 |
| `contractor_hours` | Number | Hours bought from outside contractors | 80 |
| `contractor_cost_usd` | Number | What those hours cost | 9600 |

### `headcount_plan` (60 rows)

The pretend source is the hiring plan kept in Workday. One row is one division for one month.

| Column | Type | Meaning | Example |
| --- | --- | --- | --- |
| `month_start_date` | Date | First day of the month | 2026-08-01 |
| `division_id` | Text | The division | `DIV-SUPPORT` |
| `planned_headcount` | Number | Employees the budget assumed for that month | 4 |
| `actual_headcount` | Number | Employees actually on staff | 3 |
| `planned_hire_annual_cost_usd` | Number | Yearly loaded cost of each planned extra hire | 130000 |

An avoided hire is a month where `planned_headcount` is above `actual_headcount`. The mock company keeps 3 employees per division, so the plan can call for a fourth during the AI period.

## How the tables join

The three groups of tables meet on four shared keys, and two extra links tie them together more tightly.

&#91;embedded content: how the input tables join · 3 groups, 4 shared keys\]

The AI usage log ties each AI charge to a task through the task ID. Customer and deal IDs tie tasks to financial results. Everything else lines up on division, project, employee and date.

### Which keys each table carries

Finance tables stop at division and month, so they can be compared with task data only after the task data is summed to that level.

| Table | Division | Project | Employee | Date column |
| --- | --- | --- | --- | --- |
| `billing_charges` | In `Tags` | In `Tags` | In `Tags`, seat charges only | `ChargePeriodStart` |
| `timesheet_entries` | Through the project | Yes | Yes | `week_start_date` |
| `tasks` | Yes | Yes | Yes | `completed_at` |
| `ai_usage_events` | Through the task | Through the task | Yes | `event_timestamp` |
| `sales_deals` | Through the project | Yes | Yes | `close_date` |
| `customer_subscriptions` | No | No | No | `renewal_date` |
| `ledger_monthly` | Yes | No | No | `month_start_date` |
| `overtime_and_contractor_spend` | Yes | No | No | `month_start_date` |
| `headcount_plan` | Yes | No | No | `month_start_date` |

The `customer_subscriptions` table has none of the three identifiers. It joins to `tasks` and `sales_deals` through `customer_id` instead.

### Row counts

Row counts appear beside each table name above. The largest table is `billing_charges`, at about 20,000 rows. That assumes 5 cloud service lines for each of 10 projects on each of 365 days, plus daily AI usage rows and monthly seat rows in the AI period.

## Open decisions

Six choices are still open before any mock data is generated.

- [ ] **Holdout for customers.** Tasks are assigned to the holdout one at a time, but retention is measured per customer. Should each customer sit wholly in one group, so retention can be compared between groups?
- [ ] **Size of the AI effect.** How much faster should AI-supported tasks be in each division? One option is to give one division no effect, to check the dashboard shows a flat result plainly.
- [ ] **Imperfect compliance.** Should a few holdout tasks show AI was used anyway, and a few AI-supported tasks show it was not?
- [ ] **Untagged cloud charges.** Is 10% the right share of charges to leave without a division or project?
- [ ] **Project names.** Are the ten placeholder project names acceptable?
- [ ] **File format.** Should the mock tables be saved as CSV files or as Parquet files (a compact file format that stores data by column)?
