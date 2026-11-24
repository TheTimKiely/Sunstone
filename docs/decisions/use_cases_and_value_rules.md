# Use cases and value rules: decisions

The source of truth for how the mock AI value dashboard values its ten use cases.
The two sections below are copied verbatim from `docs/prompts/claude-code-prompt-use-cases.md`.
The resolutions after them were agreed on 23 November 2026, when the plan in
`docs/use_case_implementation_plan.md` showed where these rules met the data.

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
