# Use cases, value units and value rules: implementation plan

Phase 0 of `docs/prompts/claude-code-prompt-use-cases.md`. Draft for approval, 23 November 2026.
Nothing has been changed yet. Phases 1 to 4 start after you approve this plan and answer the
five decisions in section 2.

---

## 1. What exists today

| Item | Finding |
| --- | --- |
| Location | `src/workloads/metrics_dashboard/`: generator, validator, metrics, charts, Streamlit app, `data/` (12 CSVs), README, `requirements.txt`. None of it is committed to git yet. |
| Copies | `src/workloads/data/ai_value_dashboard_mock/` and `src/workloads/data/generate synthetic data.py` are byte-for-byte copies of the generator, validator and data. |
| Data dictionary | `src/workloads/data/AI Value Dashboard Input Data Dictionary.md`. It is out of date: it describes 15 employees, 10 projects and 2 projects per division. The data has 10 employees (2 per division) and 4 projects, with Sales and Marketing sharing New Customer Acquisition. |
| Generator | One seed (`RANDOM_SEED = 20261117`). Value tiers are fixed per project in `AI_EFFECT_BY_PROJECT` (Support great, Sales medium, Finance low, Engineering negative), and overtime and contractor changes are fixed per division. It reproduces `data/` exactly, apart from Windows line endings. |
| Holdout | Tasks: 20% within each task type and month. Customer Support: whole customers. Deals: one 20% holdout flag per deal, which its proposal, quote and follow-up tasks inherit. |
| Rework | Not a separate record: a reworked task gets 35% more hours and `needed_rework = true`. |
| Leads | Lead qualification tasks exist (about 20 a month), but there are no lead records and no link to deals. |
| Seats | One seat per employee per month in `billing_charges.csv` ($40, or $60 in Engineering). Each employee works on both of their division's task groups, so each seat is shared by two use cases. |
| Dashboard | Four panels (AI spend, operational impact, value captured, net value), each a bar chart with a switchable pie, stacked bar or waterfall. |
| Tests | None. Ruff, which CI now runs, reports 11 findings in these files (6 of B905, 2 of B023, 2 of I001, 1 of UP035). |

**Task types match the prompt exactly**, so no mapping is needed:

| Use case | Task types in `tasks.csv` |
| --- | --- |
| `UC-SUPPORT-01` | Billing question, Technical issue |
| `UC-SUPPORT-02` | Onboarding call |
| `UC-SALES-01` | Proposal drafted, Price quote |
| `UC-SALES-02` | Customer follow-up |
| `UC-MKT-01` | Campaign brief, Content piece |
| `UC-MKT-02` | Lead qualification |
| `UC-ENG-01` | Bug fix, New feature |
| `UC-ENG-02` | Code review |
| `UC-FIN-01` | Invoice processed, Expense report review |
| `UC-FIN-02` | Account reconciliation |

---

## 2. Decisions needed before Phase 1

The prompt asks me to stop where its rules conflict with the code or the data. These five do.

### 2.1 The "deal won" Shapley cells are too small at a 20% no-AI share (conflicts with Decision 6)

The AI period has 180 deals, of which 149 close (win or loss) inside the data. If each of the
three no-AI groups (`UC-MKT-02`, `UC-SALES-01`, `UC-SALES-02`) holds 20% of opportunities
independently, the expected closed deals per combination are:

| Combination | Closed deals | Won (at about 30%) |
| --- | ---: | ---: |
| All three AI on | 76 | 23 |
| Two on, one off (each of 3) | 19 | 6 |
| One on, two off (each of 3) | 5 | 1.4 |
| **All three off (the base)** | **1.2** | **0.4** |

The base cell, which Decision 6 uses for every Shapley term, will often be empty or hold one deal,
so its win rate, and with it every credit, is undefined or meaningless.

- **A (recommended):** assign each of the three no-AI groups at **50%**, independently. Each of the
  eight cells then holds about 19 closed deals. The rule "use cell means, with all three off as the
  base" works as written. The cost: only about 1 in 8 opportunities gets all three AI tools, so
  this is a factorial experiment rather than a 20% holdout. Volumes stay as they are.
- **B:** keep 20%, and estimate the eight cell means from a model (win rate on the three on/off
  flags) instead of raw cell means. This departs from "cell means".
- **C:** keep 20% and raw cell means, and report "not computable" whenever a cell is empty. That
  will be most seeds.

### 2.2 The two Support use cases share one renewal experiment

Phase 2 puts each customer wholly in or out of AI for both `UC-SUPPORT-01` (tickets) and
`UC-SUPPORT-02` (onboarding). The renewal lift is then one joint effect that cannot be separated,
yet the value table gives each its own outcome value. Counting the lift for both would count it
twice.

- **A (recommended):** compute one renewal outcome value for the pair, with its range, and credit
  half to each use case, labelled "shared renewal outcome, split equally". It is a two-member
  credit group, like "deal won".
- **B:** give each customer two independent flags (tickets and onboarding) and split by Shapley,
  as for "deal won". This changes the Phase 2 instruction, and has the same small-cell problem:
  211 renewals in the AI period.

### 2.3 The existing "Value captured" panel counts revenue

`calculate_retained_annual_revenue` counts a full year of subscription **revenue** for each extra
customer retained. The prompt says value is always margin, never revenue.

- **A (recommended):** switch that component to retained annual **margin**, using the new
  `annual_margin_usd`, and take the extra sales margin from the new "deal won" calculation, so the
  old and new panels agree. The existing panel's numbers will drop.
- **B:** leave the four existing panels as they are. Only the new panels follow the rule.

### 2.4 Money as floats, not Decimal

Your CLAUDE.md asks for `Decimal` in Python. The generator and dashboard use pandas floats, and
bootstrap and Shapley calculations over thousands of resamples are statistical estimates.

- **Recommended:** keep float64 in this synthetic analytics module, round to cents only for
  display, and say so in the module docstring. Keep `Decimal` for the FOCUS billing pipeline.

### 2.5 Which copy is the real one

- **Recommended:** work only in `src/workloads/metrics_dashboard/`. Move the data dictionary there as
  `docs/data_dictionary.md`, and correct its stale parts. Leave `src/workloads/data/`, the two zip
  files and the `.docx` files uncommitted and untouched. I suggest deleting the duplicate copies
  afterwards, but only if you say so.

---

## 3. Where the files go

Paths in the prompt are read as follows: `docs/...` at the repository root, next to
`docs/prompts/`; `data/...` relative to the dashboard folder.

### New files

| File | Purpose |
| --- | --- |
| `docs/decisions/use_cases_and_value_rules.md` | The prompt's "Decisions" and "Outcome value rules", copied verbatim (Phase 1) |
| `src/workloads/metrics_dashboard/value_driver_settings.py` | Every driver range and base rate, each with a comment (decision 7) |
| `src/workloads/metrics_dashboard/value_calculations.py` | All Phase 3 calculations; no chart or Streamlit code |
| `src/workloads/metrics_dashboard/use_case_panels.py` | Turns calculation results into the new dashboard panels |
| `src/workloads/metrics_dashboard/docs/data_dictionary.md` | The corrected and extended data dictionary |
| `data/use_cases.csv`, `data/leads.csv`, `data/defects.csv`, `data/payment_errors.csv`, `data/content_agency_prices.csv` | New tables (section 4) |
| `data/generation_summary.json` | Seed used, seeds tried, drivers drawn, the level each use case reached, and which use cases trend up and down |
| `tests/test_value_calculations.py`, `tests/test_use_case_generator.py` | Unit tests; they run in CI |

### Changed files

| File | Change |
| --- | --- |
| `generate_synthetic_data.py` | Random drivers instead of fixed tiers; seed search; leads, defects, payment errors, rework records, three deal flags, shipped dates, margins; CSVs written with `\n` line endings so the seed reproduces the files exactly on any computer |
| `validate_synthetic_data.py` | Replace the fixed "great, medium, low, negative" order check with the decision 7 level check; check the new keys join |
| `ai_value_metrics.py` | Exclude rework records from task counts; the revenue-to-margin change, if you choose 2.3 A |
| `ai_value_charts.py` | A point-and-whisker chart for ranges; method labels |
| `ai_value_dashboard.py` | Two new tabs and their sidebar settings; the "Synthetic: effects assigned at random" label |
| `README.md` | New tables, settings and tabs |
| `.gitignore` | Nothing expected |

---

## 4. New tables and columns

### `use_cases.csv` (new, 10 rows)

| Column | Example | Notes |
| --- | --- | --- |
| `use_case_id` | `UC-SUPPORT-01` | |
| `name` | Ticket reply drafting | Short name from the "What AI does" column |
| `division` | `DIV-SUPPORT` | The division ID, so it joins to `divisions.csv` |
| `project` | `PRJ-SUPPORT-01` | The project ID |
| `ai_tool` | Support reply assistant | Both use cases in a division use the division's existing assistant, which is why they share a seat |
| `value_unit` | Ticket resolved | |
| `headline_value_rule` | `cost_avoided` | One of `cost_avoided`, `agency_price`, `cost_avoided_at_contractor_rate`, `rework_cost_of_caught_defects`, `cost_avoided_plus_payment_errors_caught` |
| `outcome_metric` | `renewal_rate` | `renewal_rate`, `win_rate`, `lead_to_won_deal_rate` or empty |
| `outcome_margin_source` | `customer_subscriptions.annual_margin_usd` | Or `sales_deals.deal_margin_usd`, or empty |
| `outcome_credit_group` | `customer_renewal` | `deal_won`, `customer_renewal` (if 2.2 A) or empty |
| `evidence_level` | 0.90 | Per use case; the dashboard can override it for all |

### `tasks.csv` (new columns)

| Column | Meaning |
| --- | --- |
| `use_case_id` | From the task type |
| `quality_status` | `first_time`, `after_rework`, `abandoned` or `value_lost`. Empty on rework records, which are cost rows, not units. |
| `ai_request_count` | AI requests the task made, from the usage log: 0 without AI, and empty only where the count is unknown |
| `rework_of_task_id` | Set on rework records, and points to the original task. A rework record is a row of its own, so its hours (and any regenerated AI requests) are counted, and it is charged to the original task's month. |
| `lead_id` | Set on lead qualification tasks |
| `shipped_at` | Set on Bug fix and New feature tasks that shipped |

`needed_rework` stays and becomes "this task has at least one rework record", so the existing
panels keep their meaning.

### `sales_deals.csv` (new columns)

`lead_id`; `deal_margin_usd` (deal amount minus cost to deliver); and three no-AI flags,
`lead_qualification_assignment_group`, `proposal_and_quote_assignment_group` and
`follow_up_assignment_group` (`ai_supported` or `holdout`). The existing `assignment_group`
stays for baseline deals and is set to `ai_supported` in the AI period only when all three flags
are on.

### Other tables

| Table | Columns |
| --- | --- |
| `leads.csv` (new) | `lead_id`, `created_at`, `qualification_task_id`, `was_qualified`, `deal_id` (when qualified), `lead_qualification_assignment_group`, `measurement_period` |
| `customer_subscriptions.csv` | Add `annual_margin_usd`: 12 times monthly recurring revenue times the gross margin share. The ledger's existing cost-of-sales share gives 64%. |
| `content_agency_prices.csv` (new) | `asset_type` (Campaign brief, Content piece), `agency_price_usd`, `price_basis` |
| `defects.csv` (new) | `defect_id`, `code_review_task_id`, `was_caught_in_review`, `rework_hours_if_not_caught`, `found_at` |
| `payment_errors.csv` (new) | `payment_error_id`, `task_id`, `error_amount_usd`, `was_caught`, `found_at` |

---

## 5. How each figure is calculated

**Cost per unit** for a use case and month = (labor cost of every task in it, including rework
records charged back to the original month, abandoned and value-lost tasks, plus AI usage cost,
plus the seat cost share) divided by units. Units are tasks with `first_time` or `after_rework`.
Labor is hands-on hours times the employee's loaded hourly rate. "Without AI" uses the holdout
(no-AI) group of the same task type.

**First-pass rate** = `first_time` units divided by all units.

**Seat cost split** per employee and month, labelled with the method used:
- by requests: the seat price times the use case's share of that employee's AI requests that month;
- equal split: the seat price divided by the use cases sharing the seat (2);
- the equal split is used automatically for any employee-month with missing or zero request counts.

A use case is flagged when its headline return is below 0 under the equal split but 0 or more
under the request split.

| Use case | Headline value per unit | Outcome value |
| --- | --- | --- |
| Support 01, 02 | Cost avoided | Renewal: change in renewal rate times customers times annual margin; shared per 2.2 |
| Sales 01, 02; Marketing 02 | Cost avoided | Deal won: change in win rate times opportunities times margin per won deal, credited by Shapley, with an equal split for comparison |
| Marketing 01 | Agency price for the asset type, minus the cost per unit with AI | None |
| Engineering 01 | Cost avoided, with hours valued at the contractor rate ($120 an hour) instead of employee rates | None |
| Engineering 02 | (Caught defects per review with AI, minus without) times the rework hours each would have caused times the hourly rate, minus the AI cost per review | None |
| Finance 01 | Cost avoided, plus (payment error dollars caught per unit with AI, minus without) | None |
| Finance 02 | Cost avoided | None |

- **Return per dollar of AI cost** = headline value divided by AI cost, where AI cost is usage plus
  seat share, split by requests. Every headline value above is already net of AI cost, so this is a
  net return. Levels: great 3 or more, medium 1 to 3, low 0 to 1, negative below 0.
- **Value view versus unit economics view:** the value view multiplies the labor-hour parts by the
  realization rate (decision 4). Agency prices and payment errors caught are already cash, so they
  are not scaled.
- **Outcome value:** the change in rate against the no-AI group, times units, times margin. The 90%
  range comes from a bootstrap: resample the outcome units within each group with replacement,
  2,000 times, with a fixed seed. For "deal won", the whole Shapley calculation is resampled over
  opportunities, so each credit gets its own range. Open deals and pending renewals are left out,
  and the count left out is logged.
- **Inclusion rule:** add the outcome value to the headline when the whole range is above 0;
  subtract it when the whole range is below 0; flag without changing the headline when the likely
  value is below 0 but the range includes 0. Every decision is logged. `evidence_level` sets the
  range: 0.90 gives the 5th to 95th percentile.

---

## 6. Generator changes (Phase 2)

- **Drivers per use case**, drawn at random within ranges in `value_driver_settings.py`:
  - adoption rate
  - share of AI output that is usable
  - review minutes per unit
  - rework rate with AI relative to without
  - AI usage cost per request relative to the labor it saves
  - realization rate

  Two base rates the prompt does not name, also drawn per use case and documented in the settings
  file:
  - the share of a task's hands-on time that usable AI output replaces, without which hours saved
    are undefined
  - the outcome lift for the five outcome use cases (renewal and win-rate change when AI is on),
    which can be negative
- **Hours with AI** = base hours times (1 − usable share times replaceable share), plus review
  minutes. Unusable output triggers regenerated requests, which are counted as AI cost.
- **Level constraint:** after generating, run `value_calculations` on the result. If each of the
  four levels doesn't appear at least twice, in different divisions, try the next seed. The seed
  used and the seeds tried go into `generation_summary.json` and the log.
- **Trends:** two use cases are picked at random with the seed. One gets adoption rising across the
  six months, and the other gets rework creeping up. Both are recorded.
- **No-AI groups:**
  - customers for Support, as today
  - three independent flags per opportunity for "deal won" (share per 2.1)
  - tasks within each task type and month everywhere else, as today
- **Leads:** about 45 a month, of which about two-thirds qualify and become deals, keeping the
  current 30 deals a month. Lead qualification tasks therefore roughly double (about 22 to about
  45 a month). Every deal carries its `lead_id`.
- **Quality status:**
  - **Rework** is a separate record 1 to 20 days later, kept inside the data window.
  - **Abandoned** comes from a base rate per use case. A lead that does not qualify is recorded as
    `abandoned`, because it produces no unit.
  - **Value lost** applies to tasks on lost deals, and to tickets of customers who cancelled at
    their renewal. Tasks on open deals count as units.
- **Shipped dates:** every completed Bug fix and New feature that isn't abandoned ships 0 to 10 days
  later, inside the data window.
- **Defects:** a rate per code review, with a catch rate that differs with and without AI.
- **Payment errors:** a rate per invoice and expense check, with a catch rate that differs with and
  without AI.
- **Overtime, contractor spend and the avoided hire** follow the saved hours times the realization
  rate, so the existing panels agree with the drivers, instead of fixed levels per division.
- **Volumes** stay as they are, apart from leads.

---

## 7. Dashboard (Phase 4)

- **Unit economics tab**, switchable by use case or by division:
  - cost per unit with and without AI, and its monthly trend
  - first-pass rate, margin per unit and cost avoided
  - a seat-split toggle (by requests or equal), with the method in every label and the
    "unprofitable only because of the equal split" flag
  - the same layout as today: a bar chart, with a switchable pie or stacked bar beside it
- **Outcome value tab** for the five use cases:
  - the likely value as a point, with its 90% range as a whisker
  - whether it is included in the headline, and the warning flag
  - an `evidence_level` setting in the sidebar
  - for "deal won", the Shapley split shown next to the equal split
- **Labels:** every chart says which cost type it uses ("labor plus AI cost"), the date range
  (May to October 2026), and "Synthetic: effects assigned at random", with the seed.
- **Out of scope:** the risk-adjusted panel.

---

## 8. Tests (Phase 3, run in CI)

Small, hand-checkable fixtures, not the generated data:

- **Rework is counted once:** a reworked unit counts as one unit, and both its tasks' costs are
  included, in the original month.
- **Seat split:** the request split matches the shares; with request counts missing, the equal
  split is used and labelled.
- **Shapley:** credits add up to the total lift; three identical effects get equal credit; an
  example worked out by hand.
- **Inclusion rule:** a clear gain is added; an unclear gain is not; a clear loss is subtracted; an
  unclear loss only raises the flag; raising `evidence_level` makes both directions stricter.
- **Level classification boundaries** at 0, 1 and 3.
- **The committed data meets the level rule:** each level appears at least twice, in different
  divisions.

The tests import the dashboard modules by adding the dashboard folder to the import path, because
these modules import each other by name. The calculation and test modules use only pandas and
numpy, which CI already installs, so CI does not need Plotly.

---

## 9. Order of work

1. Create branch `use-cases` from `main`.
2. Make one commit per phase, after its tests pass, on that branch. It holds only the files this
   work touches. Your other uncommitted files and staged entries are left out.
3. **Phase 1:** the decisions doc, `use_cases.csv`, the new columns, and the corrected data
   dictionary. The first commit also adds the existing dashboard files, so the Ruff findings are
   fixed there.
4. **Phase 2:** the generator, regenerated data, and the validator.
5. **Phase 3:** `value_calculations.py` and the tests.
6. **Phase 4:** the dashboard.
7. Nothing is pushed unless you ask.

---

## 10. Assumptions not in the prompt

1. Paths: `docs/...` at the repository root; `data/...` in `src/workloads/metrics_dashboard/`.
2. Both use cases in a division use the division's existing AI assistant, and so share each
   employee's seat.
3. `division` and `project` in `use_cases.csv` hold IDs, not names.
4. Cost per unit includes labor, AI usage and the seat share. Every headline value is net of AI
   cost, so "return per dollar of AI cost" is headline value divided by AI cost.
5. The return used for the level check is the value view (after realization), with the seat split
   by requests.
6. Realization scales only labor-hour value, not cash items (agency prices, payment errors caught).
7. Engineering 02 and Finance 01 count only the defects and payment errors caught beyond what the
   no-AI group catches.
8. Marketing 01's value is the agency price minus our own cost per unit with AI.
9. Engineering 01 values every saved hour at the contractor rate.
10. Two base rates are added and drawn per use case: the share of hands-on time that usable output
    replaces, and the outcome lift.
11. An unqualified lead is `abandoned`. Tasks on lost deals, and tickets of customers who cancelled
    at renewal, are `value_lost`. Tasks on open deals count as units.
12. Every non-abandoned code change ships inside the data window.
13. Rework happens 1 to 20 days after the original, inside the data window.
14. Request counts come from the usage log and are never missing in the generated data. The
    equal-split fallback is exercised by unit tests.
15. The two trend use cases are chosen at random with the seed.
16. Annual margin per customer uses the ledger's 36% cost-of-sales share, which gives a 64% margin.
17. Leads rise to about 45 a month. Deals stay at 30 a month.
18. Overtime, contractor spend and the avoided hire are derived from realized saved hours instead
    of fixed levels per division.
19. CSVs are written with `\n` line endings, so a seed reproduces identical files everywhere.
20. Money stays float64 in this synthetic module (2.4).
