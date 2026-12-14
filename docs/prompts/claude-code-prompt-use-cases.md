# Implement AI use cases, value units and value rules in the mock AI value dashboard

## Context

This repository holds a mock AI value dashboard: synthetic CSV data for a company with five divisions (Sales, Marketing, Customer Support, Engineering, Finance Operations), six months of data, a baseline period before AI, and an AI period in which 20% of tasks are a holdout group with no AI support. A Python data generator produces the CSVs, and a Streamlit dashboard with Plotly charts shows AI spend, operational impact and AI value.

The data model has task types but no use cases and no unit of value, so unit economics only half works. Your job is to add use cases, value units and the value rules below, regenerate the data, compute unit economics, and show it on the dashboard.

The decisions below are final unless they conflict with something in the code. If they do, stop and tell me instead of working around it.

## How to work

- **Phase 0 first, then stop.** Read the existing generator, CSVs, data dictionary and dashboard code. Write a plan to `docs/use_case_implementation_plan.md` listing the files you will change, any new files, the new columns, and every assumption you had to make. Then stop and wait for my approval.
- **After approval, do Phases 1 to 4 in order.** At the end of each phase, run the tests, summarize what changed and what the new numbers look like, and commit with a clear message on a new branch named `use-cases`. Continue to the next phase unless something conflicts with these rules.
- **Save the rules in the repository.** Copy the "Decisions" and "Outcome value rules" sections of this prompt into `docs/decisions/use_cases_and_value_rules.md`, so the repository holds the source of truth.

## Coding standards

- Use domain-driven names that match the business: `use_case`, `value_unit`, `cost_avoided`, `realization_rate`, `outcome_value`, `seat_cost_split`. No clever or made-up names.
- Favour clarity over slickness: readable code, no repetition, sensible abstraction.
- Log what is happening, including the source, destination and size of data. For example: "Loaded 4,812 rows from data/tasks.csv", "Wrote 10 rows to data/use_cases.csv".
- Never hide or swallow a stack trace. No bare `except`, and no catching exceptions just to log and continue.
- Add or update unit tests for every calculation rule.

## The ten use cases

| ID | Division and project | What AI does | Task types covered | Value unit |
| --- | --- | --- | --- | --- |
| `UC-SUPPORT-01` | Customer Support, Support Desk | Drafts replies to customer tickets for the agent to check and send | Billing question, Technical issue | Ticket resolved |
| `UC-SUPPORT-02` | Customer Support, Support Desk | Prepares onboarding calls and writes the follow-up summary | Onboarding call | Onboarding completed |
| `UC-SALES-01` | Sales, New Customer Acquisition | Drafts proposals and price quotes from deal notes | Proposal drafted, Price quote | Proposal or quote delivered |
| `UC-SALES-02` | Sales, New Customer Acquisition | Drafts follow-up messages to prospects | Customer follow-up | Follow-up sent |
| `UC-MKT-01` | Marketing, New Customer Acquisition | Drafts campaign briefs and content pieces | Campaign brief, Content piece | Content asset published |
| `UC-MKT-02` | Marketing, New Customer Acquisition | Scores and summarises incoming leads before they go to Sales | Lead qualification | Qualified lead passed to Sales |
| `UC-ENG-01` | Engineering, Customer Portal Rebuild | Writes and edits code for bug fixes and new features | Bug fix, New feature | Code change shipped |
| `UC-ENG-02` | Engineering, Customer Portal Rebuild | Reviews code changes and flags problems | Code review | Code review completed |
| `UC-FIN-01` | Finance Operations, Month-End Close | Checks invoices and expense reports against policy and purchase records | Invoice processed, Expense report review | Invoice or expense report processed correctly |
| `UC-FIN-02` | Finance Operations, Month-End Close | Matches transactions and suggests explanations for differences when reconciling accounts | Account reconciliation | Account reconciled correctly |

If the task type names in the code differ from these, map them and list the mapping in the plan.

## Value rules per use case

| ID | Headline value per unit | Outcome value (second figure) |
| --- | --- | --- |
| `UC-SUPPORT-01` | Cost avoided | Change in renewal rate × customers × annual margin per customer |
| `UC-SUPPORT-02` | Cost avoided | Change in renewal rate × customers × annual margin per customer |
| `UC-SALES-01` | Cost avoided | Change in win rate × deals × margin per deal, credited by Shapley split |
| `UC-SALES-02` | Cost avoided | Change in win rate × deals × margin per deal, credited by Shapley split |
| `UC-MKT-01` | What an outside agency would charge for the same asset | None |
| `UC-MKT-02` | Cost avoided | Change in lead-to-deal rate × leads × margin per deal, credited by Shapley split |
| `UC-ENG-01` | Cost avoided, with contractor hours valued at the contractor rate | None |
| `UC-ENG-02` | Cost of the rework each caught defect would have caused | None |
| `UC-FIN-01` | Cost avoided, plus the dollar amount of payment errors caught | None |
| `UC-FIN-02` | Cost avoided | None |

**Cost avoided** = cost per unit without AI (from the holdout group, same task type) − cost per unit with AI.

**Value is always margin, never revenue.**

## Decisions

1. **Grain.** Two use cases per division, ten in all.
2. **Quality bar and rework.**
   - A unit counts once it meets the quality bar, even if it needed rework first.
   - Every cost stays in: failed first attempts, the rework itself, and regenerated AI output.
   - Units that were abandoned, or whose value was lost (the customer left, the deal was lost), don't count as units, but their costs stay in.
   - Report the first-pass rate (the share of units right the first time) separately.
   - Tie each rework record to the original task ID, so a fix in a later month counts against the original task's month.
3. **Kind of value.** Each use case is valued by the measure that fits it, always as margin. For sales and renewal outcomes, credit only the extra margin AI causes, measured against a no-AI group, never the full margin of every won deal.
4. **Hours saved.** The unit economics view counts saved hours at full hourly cost. The value view multiplies by the realization rate: the share of saved time that became money.
5. **Seat cost.**
   - Offer two methods with a toggle: by number of AI requests, and an equal split between the use cases that share a seat.
   - Use the equal split automatically where request counts are missing.
   - Label every figure with the method used.
   - Flag a use case that looks unprofitable only because of the equal split.
   - Drop any hands-on-hours split.
6. **Shared outcomes.**
   - `UC-MKT-02`, `UC-SALES-01` and `UC-SALES-02` all feed "deal won". Each gets its own independently assigned no-AI group, so every opportunity has three AI-on or AI-off flags, giving eight combinations.
   - Split the combined extra margin by Shapley values: each use case's added lift in win rate, averaged over every order in which the three could be switched on. Use the cell means of the eight combinations, with all three off as the base.
   - Credits must add up to the total lift.
   - Also compute an equal split for comparison.
7. **Designed effects.** Do not assign value levels by kind of use case.
   - Instead, draw value drivers per use case at random within realistic ranges: adoption rate, share of usable AI output, review minutes per unit, rework rate with AI relative to without, token cost per request relative to labor saved, and realization rate. Value should result from these drivers.
   - Classify each use case's headline return per dollar of AI cost into a level: great (3 or more), medium (1 to 3), low (0 to 1), negative (below 0).
   - Re-draw with the next seed until each level appears at least twice, in different divisions. Record the seed used.
   - Make one use case improve over the six months (for example, rising adoption) and one decline (for example, rework creeping up).
   - Put all driver ranges and base rates in one config file, with a comment on each.
   - Label the dashboard data "Synthetic: effects assigned at random."

## Outcome value rules

These apply to the five use cases with an outcome value.

1. **Headline value** is the headline value per unit times units. It is always shown.
2. **Outcome value** is the change in the outcome rate against the no-AI group, times units, times margin per outcome, with a 90% range. Compute the range by bootstrap: resample outcome units with replacement, 2,000 times, fixed seed. Always show it as a separate figure, even when it is not in the headline.
3. **A positive outcome value joins the headline** only when its whole 90% range is above zero.
4. **A negative outcome value is subtracted from the headline** when its whole 90% range is below zero. The same rule applies in both directions.
5. **Show a warning flag early.** When the likely outcome value is negative but the range still includes zero, flag the use case without changing the headline.
6. **Make the 90% level a setting** (`evidence_level`). Raising it makes the rule stricter for gains and losses alike.
7. **Log every inclusion decision:** the use case, likely value, range, evidence level, and whether the value was included and why.

## Phase 1: data model

- Add `data/use_cases.csv` with: `use_case_id`, `name`, `division`, `project`, `ai_tool`, `value_unit`, `headline_value_rule`, `outcome_metric`, `outcome_margin_source`, `outcome_credit_group`, `evidence_level`.
- Add to tasks:
  - `use_case_id`, filled from task type
  - `quality_status`: `first_time`, `after_rework`, `abandoned` or `value_lost`
  - `ai_request_count`
  - `rework_of_task_id`, for rework records that point to the original task
- Update the data dictionary with every new table and column.

## Phase 2: data generator

- Implement the random value drivers, the level constraint, the recorded seed and the two trends from decision 7.
- **Assign no-AI groups at the level where the outcome is measured:**
  - customers for renewal outcomes (`UC-SUPPORT-01` and `UC-SUPPORT-02`: all of a no-AI customer's tickets and onboarding without AI)
  - opportunities for the three "deal won" use cases, assigned independently
  - tasks everywhere else, as today
- Generate the missing records:
  - lead records with a lead ID carried onto the deal
  - margin per won deal
  - renewal date, renewal outcome and annual margin per customer
  - an agency price per kind of content asset
  - a shipped date on engineering tasks
  - defect records linked to the code review that caught or missed each one
  - payment errors with the dollar amount caught
- Keep the company small, as it is today. Outcome values will usually not clear the evidence rule at this volume. That is realistic and expected, so don't inflate volumes to make it pass.

## Phase 3: calculation module

One module, for example `value_calculations.py`, with small, named functions for:

- cost per unit with and without AI, per use case and month
- the first-pass rate
- the seat cost split by both methods
- cost avoided, and margin per unit
- the realization rate applied to the value view
- outcome value and its bootstrap range
- the Shapley and equal splits for the "deal won" group
- the headline inclusion rules

Unit tests must cover at least:

- **Rework is not counted twice:** a reworked unit counts once, and its costs are included.
- **Seat split:** the equal-split fallback is used when request counts are missing.
- **Shapley:** credits add up to the total lift, and three use cases with identical effects get equal credit.
- **Inclusion rule**, using small fixtures with clear effects rather than the generated data:
  - a clear gain is added to the headline
  - an unclear gain is not added
  - a clear loss is subtracted
  - an unclear loss only raises the flag

## Phase 4: dashboard

- Add a **Unit economics** panel, switchable by use case and by division:
  - cost per unit with and without AI, and the trend
  - first-pass rate, margin per unit and cost avoided
  - the seat-split toggle, with method labels
- Add an **outcome value** view for the five use cases: the likely value with its 90% range as a point and whisker, whether it is included in the headline, and the warning flag.
- For the "deal won" group, show the Shapley split next to the equal split.
- Keep the existing layout style: a bar chart by division or use case, with a switchable pie or stacked bar to its right.

Out of scope for now: the risk-adjusted value panel (Monte Carlo ranges and priced event risks). That comes in a later prompt.

## Done means

- All tests pass.
- The data has been regenerated with a recorded seed.
- Each of the four value levels appears at least twice, in different divisions.
- The dashboard runs and shows the new panels.
- `docs/decisions/use_cases_and_value_rules.md` and the data dictionary are up to date.
- A final summary lists every assumption you made that isn't in this prompt.
