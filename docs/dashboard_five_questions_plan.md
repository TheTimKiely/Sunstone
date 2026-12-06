# Plan: a dashboard that answers five questions

Status: approved (2026-12-05) with the recommended decisions. Phases 1 to 5 built
(2026-12-05).

## 1. Why

The dashboard should give an easy-to-read status of AI spend. Today it does not:

- **"Value" means different things on different pages.** The Overview's "Value captured"
  ($458,067) is mostly sales and renewal margin. The Value page instead multiplies hours saved by
  an assumed percentage, and prices Marketing's content at what an agency would charge. The two
  do not agree, and nothing says why.
- **Hours saved are counted two ways.** The Overview compares each task with the average task of
  its type (410 hours). The Value page compares time per finished piece of work (685 hours).
- **The names describe the method, not the meaning:** value captured, net value, unit economics,
  value view, realization rate, outcome value, evidence level, operational impact.
- **Pages open with settings** (group by, comparison basis, seat split, evidence level) before
  they answer anything.
- **The sidebar's month range applies to spend but not to value**, and only a caption says so.

## 2. The five questions

The first page answers these five, in this order, each with one sentence and one chart. The
sentences use today's data under the rules in section 4, as phase 1 calculates them.

| Question | The answer, in one sentence | Chart beneath it |
|---|---|---|
| 1. How much are we spending on AI? | We spent $17,717 on AI (billed cost) from May to November 2026, about $2,531 a month. | AI spend by month, by team |
| 2. What is it doing for us? | AI helped finish 2,231 pieces of work and saved about 685 hours of staff time. | Hours saved by team |
| 3. Is it paying for itself? | Of our 10 AI use cases, 4 clearly pay for themselves, 2 clearly cost more than they save, and for 4 it is too early to tell. Together they saved $33,901 more than the AI cost. | Savings minus AI cost, by use case |
| 4. Has it saved real money yet? | Overtime and contractor spend is $3,153 lower than before AI. | Cash saved by team |
| 5. Is it helping sales and keeping customers? | About 22 more customers renewed than we would expect without AI (95% against 83%), and that is clear. Deals worked with AI tools were won 33% of the time, against 32% with none: too early to tell. | Renewal and win rates, with and without AI |

Question 5 is always reported on its own. Sales and renewal margin is never added to the
savings in question 3.

## 3. One meaning per word

These terms are used the same way in the code, the database, the dashboard and the docs, and
each gets an entry in `docs/glossary.md`.

| Term | Meaning |
|---|---|
| AI spend | Billed cost of AI seats and AI usage. |
| Use case | One way a team uses AI, such as ticket reply drafting. There are ten. |
| Piece of work | One finished task: a ticket resolved, a proposal sent, an invoice checked. Work that was abandoned or not good enough is not a piece, but its hours still count. (Today's "unit".) |
| Comparison group | The same kind of work, in the same months, done without AI. Also called a holdout. |
| Hours saved | Hours per piece of work in the comparison group, minus hours per piece with AI, times the pieces done with AI. Includes any redoing. |
| Staff time saved | Hours saved times the hourly cost of the person who did the work (pay, benefits and overhead). |
| Other savings | Money a use case saves directly, apart from time, measured against the comparison group: payment errors caught (invoice and expense checking) and rework avoided (code review). |
| Savings minus AI cost | Staff time saved plus other savings, minus AI spend. |
| Verdict | Pays for itself, costs more than it saves, or too early to tell. |
| How sure | Clear, likely, or too early to tell (section 4). |
| Cash saved | Overtime and contractor spend below the average month before AI, plus planned hires that were not needed. By team only. |
| Effect on sales and renewals | Extra customers renewed and extra deals won with AI, compared with the comparison group. |

Words that leave the dashboard: value captured, net value, value captured per AI dollar, value
view, unit economics value, headline value, realization rate, return per AI dollar, the great,
medium, low and negative levels, outcome value, evidence level, operational impact.

## 4. The rules behind the answers

1. **AI spend.** Unchanged: billed cost (FOCUS `BilledCost`) of AI seats and AI usage, since AI
   started. AI usage on tasks still in progress counts toward their use case (built in phase
   2; before, $85 of it was tied to no use case), so the use cases add up to the bill to within
   cents. AI charges with no team tag or allocation rule are still counted in the company
   total, and shown as "Not tied to a team".
2. **Hours saved.** One method, defined in section 3, replaces today's two.
3. **Pays for itself.** The same rule for all ten use cases: savings minus AI cost above zero.
   Two changes from today:
   - Marketing content is valued by staff time saved, like the rest, not at the agency price.
     The comparison group shows the company makes this content in-house, so the agency price is
     not what it would otherwise have paid. Today: $185,095. Under this rule: $12,271.
   - Engineering's code writing is valued at its engineers' hourly cost, not the contractor
     rate. Today: $9,413. Under this rule: $6,606. Whether it saved contractor money shows in
     question 4.
4. **How sure.** Re-run the comparison 2,000 times, each time drawing the pieces of work at
   random from the ones we have (a bootstrap, which Sunstone already uses for sales and
   renewals).
   - **Clear:** at least 19 in 20 re-runs give the same answer.
   - **Likely:** at least 3 in 4 do.
   - **Too early to tell:** otherwise.

   The size of both groups is always shown beside the answer.
5. **Cash saved.** Overtime and contractor spend below the average month before AI, plus planned
   hires that were not needed.
   - It is shown by team, because each team has one overtime and contractor budget that all its
     use cases share.
   - Other things also move overtime, such as busy seasons and people leaving. So the page says
     this is what happened to spending, not proof that AI caused it.
   - This replaces the realization rate: instead of assuming what share of saved time became
     money, it looks at the spending.
6. **Sales and renewals.** Reported by outcome, not by use case.
   - **Renewals:** the renewal rate of customers whose support used AI, against the comparison
     group. The extra customers renewed, and a year of their margin.
   - **Deals:** for deals worked with any AI tool, the deals won beyond what the no-AI win rate
     predicts, and their margin.
   - Both are shown with how sure we are. How each outcome is shared between the use cases that
     fed it moves to "How we worked this out".

## 5. Pages

| Page | Answers | What is on it | Replaces |
|---|---|---|---|
| Summary | All five | The five questions, one sentence and one chart each. A first line naming the period and providers, and "data as of". | Overview |
| Spend | 1 | AI spend by month, team and service. Other cloud spend for context. The share of spend we can trace to a team. | Spend (mostly unchanged) |
| Use cases | 2 and 3 | One table, one row per use case: team, pieces of work with and without AI, hours saved, staff time saved, other savings, AI spend, savings minus AI cost, verdict, how sure. Choosing a row shows its cost per piece of work by month. | Impact, and the unit economics part of Value |
| Sales and renewals | 5 | Both outcomes, with each group's rate, size and range, and how each outcome is shared between use cases. | The outcome part of Value |
| How we worked this out | None | The rules in section 4 in plain words. The SQL, data status per billing month, sources, provenance and raw tables. | Evidence, plus the method notes now spread across pages |

- **Question 4** has its chart by team on the Summary, with a table by month in an expander. It
  has no page of its own.
- **Settings that go:**
  - "Compare AI-supported work with": the comparison group is always used, and the months
    before AI are used only for cash saved.
  - "Group by" on the Summary: teams on the Summary, use cases on the Use cases page.
  - "Seat split": seats are split by AI requests; the equal split moves to "How we worked this
    out".
  - "Evidence level".
- **The sidebar** shows only the filters that apply to the page. The month range applies to the
  Spend page. The other pages cover the time since AI started, and say so in their first line.
- **The app title** becomes "AI spend: what we get for it" (today "AI value explorer").

## 6. What changes in the code

- **`value_calculations.py`** becomes the one home for the rules in section 4 (built in
  phase 1):
  - `use_case_savings`: questions 2 and 3, one row per use case, with columns named as in
    section 3 (`hours_saved`, `staff_time_saved_usd`, `other_savings_usd`, `ai_spend_usd`,
    `savings_minus_ai_cost_usd`, `how_sure`, `verdict`);
  - `cash_saved`: question 4, by team;
  - `effect_on_renewals` and `effect_on_deals`: question 5.

  Going out in phase 3: the realization, agency-price and contractor-rate rules, the return
  levels, the inclusion decision, and the Overview's second way of counting hours.
- **`ai_value_metrics.py`** keeps loading and spend. Its value captured, net value and
  operational impact panels go.
- **`company_simulation/use_cases.py`:** `headline_value_rule` becomes `other_savings`, with
  the values `none`, `payment_errors_caught` or `rework_avoided` (built in phase 3, with
  migration `sql/013_use_case_other_savings.sql`). The `evidence_level` column, which only
  the old inclusion decision read, goes too.
- **Pages:**
  - `overview.py` becomes `summary.py`;
  - `impact.py` and `value.py` become `use_cases.py` and `sales_and_renewals.py`;
  - `evidence.py` becomes `how_we_worked_this_out.py`.
- **Simulation:**
  - The realization rate stays. It is the hidden driver that turns saved time into lower
    overtime in the simulated company, so it is the answer key that question 4 should find. It
    just stops being shown as a number.
  - The seed search's level rule (four return levels, each twice) becomes a verdict rule: at
    least two use cases that pay for themselves and two that cost more, in different teams
    (built in phase 3). It matters only when a seed is chosen again: the existing company was
    chosen by the level rule, and meets the verdict rule too. The weekly run's
    `generation_summary.json` records each use case's verdict, and the rule its seed was
    chosen by.
- **Tests:**
  - Rewrite `test_value_calculations.py` for the new rules, with small hand-checkable data.
  - Update `test_postgres_ai_value_explorer.py` (the answer sentences),
    `test_postgres_company_tables.py` (files and database agree),
    `test_use_case_generator.py` (the verdict rule) and `test_dashboard_data.py`.
- **Docs:**
  - Rewrite `docs/DASHBOARD.md` around the five questions.
  - Update the glossary, the decision record `docs/decisions/use_cases_and_value_rules.md`
    (decisions 4 and 7, and the Marketing rule), and the example company section of
    `docs/DATA_FLOW_WALKTHROUGH.md`.
  - The two Word documents in `src/workloads/metrics_dashboard/docs/` are yours. They will be
    out of date, and I will not edit them.

## 7. Phases

Each phase ends with the tests passing, a check in the browser, and a commit to main.

1. **The rules (built).** The new rules in `value_calculations.py`, with tests. The dashboard
   still shows the old pages. The Overview's cash figures now come from `cash_saved`, and the
   old renewal outcome from `effect_on_renewals`, so each rule is defined once.
2. **Summary page (built).** The five answers, the new title, and the trimmed sidebar.
   - The Summary is the first page and takes no filters. Every other page shows only the
     filters it reads, and each filter keeps its choice when you change page.
   - Until phase 3, the old Overview, Impact, Value and Evidence pages stay under "Older
     pages" in the top menu.
3. **The other pages (built).** Use cases, Sales and renewals, and How we worked this out. The
   old Overview, Impact and Value pages are removed, with the rules only they used, and the use
   case catalog's `headline_value_rule` becomes `other_savings`.
   - How each outcome is shared between use cases is a table on Sales and renewals; How we
     worked this out explains the method.
   - Only the Spend page has filters.
4. **Docs (built).** `DASHBOARD.md`, the glossary, the decision record and the walkthrough,
   with the READMEs and the other docs that named the old pages.
5. **Realistic sales and renewal effects (built).** Each use case's effect is now drawn between
   1 fewer and 3 more out of every 100, with the evidence in `value_driver_settings.py`, and the
   history was simulated again with the same seed; see the last section of
   `docs/decisions/use_cases_and_value_rules.md`.
   - The problem: the simulation plants an 11-point renewal lift, which the dashboard
     measures clearly (12 points), and a 7.6-point win-rate lift for deals with all three AI
     tools. Both need checking against published figures; the renewal lift looks too large.
   - The fix: lower the planted effects to published ranges, with a source for each. Then
     regenerate the history once, keeping the old files on disk as before.
   - This changes the data, not the dashboard.

## 8. Decisions

1. **How sure:** 19 in 20 re-runs for clear, 3 in 4 for likely. Recommended.
2. **Sales and renewals on the Summary in counts, not dollars**, such as "22 more customers
   renewed", with dollars on their own page. Recommended, so the Summary does not set
   margin (today $160,498 for renewals and $10,560 for deals) beside $17,717 of AI spend.
3. **Drop the "compare with the months before AI" switch.** Recommended.
4. **Phase 5:** after phases 1 to 4. Recommended.
