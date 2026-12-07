# Use cases and value rules: decisions

The source of truth for how the mock AI value dashboard values its ten use cases.
The two sections below are copied verbatim from `docs/prompts/claude-code-prompt-use-cases.md`.
The resolutions after them were agreed on 23 November 2026, when the plan in
`docs/use_case_implementation_plan.md` showed where these rules met the data.

Several of these decisions were changed on 5 December 2026, when the dashboard was rebuilt
around five plain questions (`docs/dashboard_five_questions_plan.md`). The original text is kept
as it was; the last two sections say what changed and why.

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

## Resolutions agreed during planning

1. **"Deal won" no-AI groups are 50%, not 20%.** Each of `UC-MKT-02`, `UC-SALES-01` and
   `UC-SALES-02` gets its own no-AI group of 50% of opportunities, assigned independently, so each
   of the eight combinations holds about one eighth of the deals. At 20%, the "all three off" base
   cell would hold about one closed deal, and the Shapley credits measured against it would be noise.
2. **The two Support use cases share one renewal outcome.** A customer's tickets and onboarding are
   both with AI or both without, so their renewal lift cannot be separated. It is computed once,
   with one range, and credited half to `UC-SUPPORT-01` and half to `UC-SUPPORT-02`, labelled
   "shared renewal outcome, split equally".
3. **Retention value is margin, not revenue,** in the existing "Value captured" panel too, and that
   panel takes its extra sales margin from the same "deal won" calculation as the new panels.
4. **Money is float64 in this synthetic module,** rounded to cents only for display. Bootstrap and
   Shapley figures are statistical estimates. `Decimal` remains the rule for the FOCUS billing
   pipeline.
5. **`src/workloads/metrics_dashboard/` is the only copy worked on.** The data dictionary moves there
   as `docs/data_dictionary.md`. The duplicate copies in `src/workloads/data/` are left untouched.

## Changes with the five-questions dashboard (5 December 2026)

The dashboard now answers five questions: how much we spend on AI, what it does for us,
whether it pays for itself, whether it has saved real money, and whether it helps sales and
renewals. Each answer has one rule, the same for every use case. These changes follow.

1. **Decision 2: a unit is now called a piece of work.** The rule is unchanged: it counts once
   it meets the quality bar, redoing counts against it, and abandoned work is not one but its
   costs stay in. The first-pass rate is no longer reported.
2. **Decision 3: every use case is valued the same way.** Savings minus AI cost is staff time
   saved (hours saved at the hourly cost of each person who did the work) plus other savings,
   minus AI spend.
   - Marketing content (`UC-MKT-01`) is valued by staff time saved, no longer at the agency
     price. The comparison group shows the company makes this content in-house, so the agency
     price is not what it would otherwise have paid.
   - Code writing (`UC-ENG-01`) is valued at its engineers' hourly cost, no longer at the
     contractor rate. Whether it saved contractor money shows in cash saved.
   - Payment errors caught (`UC-FIN-01`) and rework avoided (`UC-ENG-02`) stay, as other
     savings. The use case catalog's `headline_value_rule` became `other_savings`.
   - Sales and renewal margin is reported on its own and never added to the savings.
3. **Decision 4: hours are counted one way, at full hourly cost.** The dashboard no longer
   multiplies by the realization rate. Cash saved looks at what happened to overtime,
   contractor spend and planned hires instead of assuming a share of saved time became money.
   The realization rate stays in the simulation, as the hidden driver that turns saved time
   into those savings: the answer that cash saved should find.
4. **Decision 5: seats are split by AI requests in every answer**, with the equal split used
   automatically, and labelled, where request counts are missing. There is no toggle; the
   equal split is shown beside it on the How we worked this out page, for comparison. The flag
   for a use case that looks unprofitable only because of the equal split goes, since the
   equal split no longer decides anything.
5. **Decision 6: Shapley values now share the extra deals won.** In each combination of the
   three sales tools, the extra wins (its win rate minus the win rate with no AI tool, times its
   deals) are shared between the tools used in it by Shapley values, so the shares add up to
   the extra deals won. The equal split for comparison goes. Renewals are still shared equally
   between the two Support use cases (resolution 2). Both are shown on the Sales and renewals
   page.
6. **Decision 7: verdicts replace value levels.** Each use case pays for itself, costs more
   than it saves, or it is too early to tell. The seed is now chosen by the verdict rule: at
   least two use cases pay for themselves and two cost more than they save, each pair in
   different divisions. The existing company's seed (20261143) was chosen by the level rule,
   which `company.json` records; it meets the verdict rule too.
7. **The outcome value rules are replaced.** There is no headline for an outcome to join or
   leave. Every answer says how sure it is: the comparison is re-run 2,000 times from a fixed
   seed, and it is clear when at least 19 in 20 re-runs agree, likely at 3 in 4, and otherwise
   too early to tell. Sales and renewals give a range: the middle 9 in 10 re-runs. The
   `evidence_level` setting and the logged inclusion decisions went with these rules.
8. **Resolution 3:** the Value captured panel is gone. Extra renewals and extra deals won are
   still worth their margin, not their revenue.

## Realistic sales and renewal effects (5 December 2026)

Decision 7 asks for value drivers drawn "within realistic ranges". The change in the renewal or
win rate when a use case's AI is on was drawn between 4 fewer and 10 more out of every 100. For
the two Support use cases together, that planted 11 more renewals out of every 100 customers,
more than any published study supports.

1. **The range is now 1 fewer to 3 more out of every 100, per use case** (`OUTCOME_LIFT_RANGE`
   in `src/sunstone/company_simulation/value_driver_settings.py`, which lists the evidence).
   Together, that is from 2 fewer to 6 more customers renewed, and from 3 fewer to 9 more deals
   won, out of every 100. No published study has measured renewals after adding AI to support;
   randomized studies of AI in selling find about 1 to 3 more deals won per 100, and the top of
   the range reaches the vendors' higher, unrandomized figures. A narrower range (1 fewer to 2
   more) was tried first; this one was chosen so that an effect on renewals can still show.
2. **The history was simulated again with the same seed (20261143)**, so every other value
   driver is unchanged. The earlier weekly files are kept, unchanged, in
   `data/raw/synthetic/replaced_2026-12-05/`. Fewer renewals mean fewer support tickets, and
   the random details after the first different renewal are drawn afresh, so every figure
   moved, not only sales and renewals. The verdict rule still holds on the data through the
   week ending 29 November 2026: three use cases pay for themselves and three cost more than
   they save, each pair in different divisions.

## The total cost of AI (6 December 2026)

Question 3 compared each use case's savings with its AI spend only: the AI vendor's bill. Having
AI costs more than that: the cloud services around each use case, and people's time to learn the
tools, look after them, and build and look after each use case. The FinOps Foundation calls the
whole amount the total cost of AI. The plan, with its sources and estimates, is
[`docs/total_cost_of_ai_plan.md`](../total_cost_of_ai_plan.md). These decisions were approved as
recommended.

1. **The name is "total cost of AI",** the FinOps Foundation's term. "AI spend" keeps its
   meaning, the AI vendor's bill, and is now the first two of six cost categories: AI seats, AI
   model usage, cloud services that support AI (all billed cost), and staff time on training,
   on looking after the AI tools, and on building and looking after use cases (staff cost).
2. **Question 3 subtracts the total cost of AI.** Decision 3 above now reads: savings minus the
   total cost of AI is staff time saved plus other savings, minus the use case's total cost of
   AI. The column keeps its name, `savings_minus_ai_cost_usd`.
3. **Shared costs are spread by share of AI spend.** Costs whose source names a use case go
   straight to it: tagged cloud services and Jira issues. AI seats are split by AI requests
   (decision 5), and AI model usage by the requests on the use case's work. Training, looking
   after the tools and cloud services with no use case are shared, and each use case takes its
   share of AI spend.
4. **The example company has supporting cloud services:** a search index of past answers for
   ticket reply drafting and logs of the AI requests for every use case, about $150 a month in
   all, each charge tagged with its use case (an assumption).
5. **The middle amount of staff time:** 5 hours of training per person in the first 4 weeks of
   AI use (BCG, *AI at Work 2025*), 1 hour a week of looking after the tools by Finance
   Operations, and 10 hours a week across the two engineers for the first 8 weeks on the use
   cases, then 3 (assumptions). The values are in `company_simulation/parameters.toml`.
6. **One-time outside purchases are left out,** and the dashboard says so. There are none in
   the data. Time spent working with AI is left out too, because the hours saved already
   subtract it.
7. **Staff time comes from where a real company keeps it:** Jira issues, each naming its use
   case, for building and looking after use cases; two timesheet time codes, AI training
   (PRJ-AI-01) and Looking after the AI tools (PRJ-AI-02), for the rest. Each hour is read from
   one place only.

Seats nobody uses are not part of this work: every cost of AI is reported, and finding waste
belongs to the later work on usage and optimization.

The history was simulated again with the same seed (20261143). Only the Jira issues, the
timesheets, the cloud bill and the ledger's cloud and AI expense changed; a check confirmed
every other table is identical. The earlier weekly files are kept, unchanged, in
`data/raw/synthetic/replaced_2026-12-06/`.

On the data through the week ending 29 November 2026, the total cost of AI from May to November
2026 is $38,418: $18,588 of AI spend, $1,070 of cloud services that support AI and $18,761 of
staff time on AI. The use cases together cost $3,368 more than they saved, where before they
saved $16,463 more than their AI spend. Three use cases pay for themselves and four cost more
than they save, each group in different divisions, so the verdict rule still holds. Ticket
reply drafting (`UC-SUPPORT-01`) moved from too early to tell to likely costs more than it
saves.
