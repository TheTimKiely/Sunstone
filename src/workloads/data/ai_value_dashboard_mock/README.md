# AI value dashboard: synthetic input data

Twelve CSV files for a mock company with 5 divisions, 10 employees (2 per division) and 4 projects.
The files follow the "AI Value Dashboard: Input Data Dictionary".

## Timeline

| Period | Months | What happens |
| --- | --- | --- |
| Baseline | November 2025 through April 2026 | No AI support |
| AI period | May 2026 through October 2026 | AI support on about 80% of work; the other 20% is a holdout with no AI |

## The four projects and the AI value each one is built to show

| Project | Divisions working on it | AI value tier | What the data shows |
| --- | --- | --- | --- |
| Support Desk (`PRJ-SUPPORT-01`) | Customer Support | Great | Much faster tickets, higher retention, less overtime and contractor spend, one planned hire not needed |
| New Customer Acquisition (`PRJ-SALES-01`) | Sales and Marketing | Medium | Faster sales tasks, a higher win rate, slightly lower agency spend |
| Month-End Close (`PRJ-FINOPS-01`) | Finance Operations | Low | Somewhat faster tasks, a small drop in overtime, value only just above the AI cost |
| Customer Portal Rebuild (`PRJ-ENG-01`) | Engineering | Negative | No time saved, rework more than doubles, contractor spend and overtime rise, the highest AI bill |

The tier is not stored in any CSV file. It is set in `generate_synthetic_data.py`, in
`AI_EFFECT_BY_PROJECT` and `OVERTIME_AND_CONTRACTOR_LEVELS_BY_DIVISION`.

## Files in `data/`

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

## Things worth knowing before charting

- Each employee works on one project, so `timesheet_entries.csv` has one row per employee per week.
- Sales and Marketing share one project. Its cloud charges are tagged to Sales, the owning division.
- About 10% of cloud charges have empty `Tags`. The ledger books those untagged charges to Engineering.
- AI usage charges in `billing_charges.csv` equal the summed `usage_cost_usd` in `ai_usage_events.csv` each month.
- Customer Support holds out whole customers, not single tickets, so retention can be compared between groups.
- Other divisions pick holdout tasks at random within each task type, so both groups have the same mix of work.
- 5% of AI-supported tasks did not actually use AI (`ai_was_used` is false). Holdout tasks never used AI.
- 30 deals have a `created_date` in October 2025. They were already open when the data starts.
- Lost and open deals name prospects that never appear in `customer_subscriptions.csv`.

## Regenerate or change the data

```
python generate_synthetic_data.py      # writes the CSV files to data/
python validate_synthetic_data.py      # checks the files and prints the effect each project shows
```

The generator uses a fixed random seed (`RANDOM_SEED`), so it produces the same files every time.
