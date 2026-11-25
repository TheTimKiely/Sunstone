# Plan: a new week of the example company's data, every week

Status: approved (2026-11-24) with the four recommendations in section 7. All five phases built (2026-11-25).

## 1. The goal

Each week, add one more week of data for the example company, in every source it has
(Zendesk, Salesforce, Jira, timesheets, the AI tools' usage logs, the cloud bill, and at month
end the finance ledger), so that:

- the new week continues from the weeks before it: the same people, customers, open deals and
  AI effects, with no visible seam;
- each source shows the patterns its real counterpart shows (weekdays, business hours,
  holidays, month and quarter ends, heavy tails, week-to-week momentum);
- weeks already generated never change, and generating the same week twice gives the same
  files;
- every number can be traced to the rule and the evidence behind it.

## 2. What current practice says, and what it means here

| Finding | What it means for Sunstone |
|---|---|
| Generative models (GANs, diffusion, LLM-based generators) learn the patterns of a **real dataset** and reproduce them ([survey](https://arxiv.org/html/2503.05954v2)). | There is no real business dataset to learn from: the company is invented. A learned model is not an option. |
| **Simulation** models are editable and explain themselves, and get the sequence of activities right; their weak point is timing, such as waiting times ([event-log study](https://pmc.ncbi.nlm.nih.gov/articles/PMC8293933/), [utility-based evaluation](https://arxiv.org/pdf/2505.22316)). | Use a simulation of the company, with explicit causes (AI support changes hands-on time, rework and outcomes). Spend most of the realism effort on timing: calendars, business hours, waiting times. |
| Simulations built without real data can only be checked for internal consistency, and **inherit the designer's assumptions**; label them as such ([causal benchmark caveats](https://arxiv.org/pdf/2603.03587), [digital twin calibration](https://arxiv.org/pdf/2604.07513)). | Every parameter is written down with its source and how strong that source is: own data, published benchmark, or assumption. |
| Quality is judged on **fidelity, utility and privacy** ([framework](https://www.degruyterbrill.com/document/doi/10.1515/jdis-2026-0038/html)). For time series: per-variable distributions, seasonal shape, autocorrelation, and "train on synthetic, test on real" ([time-series metrics](https://arxiv.org/pdf/2505.21160)). There is no agreed single score. | Without real data, fidelity means matching documented patterns, and utility means the dashboard **recovers the effects the simulation planted**. Privacy is not at stake: no real person is involved. |
| Time series are built from **trend, seasonality, calendar events and autocorrelated noise**, which interact ([survey](https://arxiv.org/pdf/2503.11411)). Resumable streams derive each period's randomness from a base seed and the period. | Weekly volumes = trend × calendar × momentum × noise. Each week's randomness is derived from the company seed and the week, so adding a week never changes an earlier one. |

Domain patterns, with the strength of the evidence:

| Source | Pattern | Evidence |
|---|---|---|
| Support tickets | Busiest Tuesday to Thursday, a drop on Friday; some tickets arrive at night and at weekends | 7 million tickets ([Jitbit](https://www.jitbit.com/news/255-lessons-learned-from-analyzing-7-million-customer-support-tickets/)): good |
| Support tickets | Morning peak, about 9 to 11 a.m. | [Zendesk benchmark](https://www.zendesk.nl/blog/benchmarking-customer-service): good, but partly inconsistent text |
| Engineering work items | Cycle and lead times are right-skewed, roughly lognormal; reported by percentiles | [Atlassian](https://jira.atlassian.com/browse/JSW-9621): practitioner view, no study |
| Sales | Deals bunch at quarter end, with deeper discounts | [vendor blog](https://www.growthspreeofficial.com/blogs/b2b-saas-discount-rate-benchmarks-2026-deal-discount-by-acv-stage-end-of-quarter-impact): weak; size is an assumption |
| AI usage | Tokens per request and per user are heavy-tailed: a few heavy users drive much of the spend | [OpenRouter study](https://openrouter.ai/state-of-ai), [practitioner analysis](https://tianpan.co/blog/2026/05/13/per-customer-cost-concentration-power-law): medium |
| Cloud bill | Exported at least daily; a month's charges keep changing until the invoice, and credits or refunds can follow | [AWS Data Exports](https://aws.amazon.com/aws-cost-management/aws-data-exports/faqs): good. Also visible in your own November bills |
| Cloud bill, AI usage | Your real AWS and Google Cloud data: credits cancelling usage, Bedrock filed under Other, input-to-output token ratios | Own data: good but small |

## 3. The algorithm

### A simulation that steps one week at a time

```
state at the end of week W-1  ─┐
calendar of week W             ├─►  simulate week W  ─►  files for week W
parameters (with sources)      │                      ─►  state at the end of week W
randomness for week W          ─┘                      ─►  checks for week W (stop if any fails)
```

- **Week:** Monday 00:00 to the next Monday 00:00, UTC (start included, end not, as FOCUS
  periods). A week is generated only once it has ended.
- **State:** everything that carries from one week to the next: people and their AI seats;
  customers and their renewal dates; leads and open deals with their stage; open work items;
  each use case's current AI adoption and effect; the cloud's running daily cost per service;
  and the last eight weeks' volumes, for momentum. It is saved after every week as a JSON file
  with a checksum, so any week can be rerun from the state before it.
- **Randomness:** each source in each week gets its own random stream, derived from the
  company seed, the week and the source name (NumPy `SeedSequence`). A week's data therefore
  never depends on later weeks, and rerunning a week reproduces it exactly.

### How each number is drawn

1. **How many events this week** (tickets, leads, work items, AI requests):
   `base rate × trend × calendar × momentum × noise`.
   - Calendar: the week's working days, holidays (US federal; Thanksgiving falls on 26
     November 2026) and month or quarter ends.
   - Momentum: a busy week tends to follow a busy week (a first-order autoregressive term in
     log space), so weekly totals do not jump at random.
   - Noise: over-dispersed, as real counts are, rather than plain Poisson.
2. **Which day, and which hour:** a day-of-week profile and an hour-of-day profile per source.
   Support has a small night and weekend share; Engineering and Finance work business days;
   Finance peaks in the close days at month end; Sales deal closings bunch towards month and
   quarter end.
3. **How long it takes:** hands-on time stays lognormal, as now. Elapsed time is counted in
   working hours, so waiting stops overnight and at weekends, which is how real cycle times
   behave.
4. **What AI changes:** the same effect model the history was generated with: adoption,
   hands-on time saved, rework, quality and outcome lift per use case, from
   `generation_summary.json`. It is moved into one module shared by both generators, so the
   rule lives in one place. Trends continue smoothly: the improving use case's adoption levels
   off along an S-curve rather than stopping at six months.
5. **AI usage:** requests per task as now; tokens per request heavier-tailed than now (a
   mixture with occasional long-context requests); a few heavy users per tool. The AI bill is
   the sum of the usage log, exactly, as it is now.
6. **The cloud bill:** daily FOCUS charges per service. Compute is lower at weekends
   (development environments off), storage grows steadily, the AI vendor's charges come from
   the usage log, and seats are billed on the first of the month.
7. **Month end:** in the first weekly run after a month closes, the monthly tables are added
   (overtime and contractor spend, headcount plan, ledger), from the month's own realized
   hours and bill, as now.

### Checks before anything is written

If any check fails, the week is not written and the run stops with the reason.

- **Structure:** every file has its columns and types; the bill is valid FOCUS 1.2; every ID
  points to something that exists.
- **Conservation:** the AI bill equals the usage log; timesheet hours cover task hours; each
  ledger month adds up.
- **Calendar sanity:** nothing outside business hours where a source has none; holidays quiet.
- **Patterns:** this week's day-of-week and hour-of-day shares, duration percentiles and token
  tail fall within bands around the target profiles.
- **Continuity:** each weekly volume is within a plausible band of the last eight weeks.
- **Recovery:** each month, the dashboard's calculations are run on the data and must recover
  the effects the simulation planted, within their ranges. This is the test that the data is
  useful for what it is for.

The results are saved beside the week's files, so the Evidence page can show them.

## 4. Where things live

- `src/sunstone/company_simulation/`, one module per area:
  - `calendar.py`: working days, holidays, day and hour profiles
  - `parameters.toml`: every rate and profile with `source` and `evidence` (own data,
    benchmark, or assumption)
  - `state.py`, `randomness.py`
  - one module per source system: support, sales and marketing, engineering, finance
    operations, timesheets, AI usage, cloud bill, month close
  - `checks.py`
  - `advance.py`: steps the simulation from the last week generated to the last complete week
- Files: `data/raw/synthetic/weeks/2026-W46/`, holding the week's files, `state.json` and
  `checks.json`. Each file gets a `file_generation` provenance event with the seed, the week,
  the generator version and the checksum of the state it started from.
- Loading: weeks are added to the database rather than replacing everything. The bill for a
  month is assembled from all its weeks and loaded as that month's complete FOCUS snapshot,
  as now.
- Command: `sunstone example advance`. It catches up every complete week not yet generated,
  then loads them and the provenance. Run it by hand, or weekly by a scheduled task.

## 5. Phases

Each phase ends with tests, a check on your database, and a commit.

1. **Foundations.** Calendar, parameters with sources, per-week randomness, and the state at
   the end of October 2026 read from the existing data. The AI effect model moves into one
   shared module; a test proves the history generator still produces byte-identical files.
2. **Operations week.** Support, sales and marketing, engineering and finance work; timesheets;
   AI usage; the checks.
3. **Bill and month close.** Daily FOCUS bill and the monthly finance tables.
4. **Advance and load.** `sunstone example advance`, adding weeks in the database, provenance,
   and the first catch-up (1 to 22 November 2026).
5. **Schedule and docs.** The weekly run, the dashboard guide, and glossary entries.

## Running it every week

`scripts\advance_example_company.bat` runs `sunstone example advance` and appends its output to
`logs\example_advance.log`. To run it every Monday at 06:00, and as soon as the computer is on
if it was off then, register it once in PowerShell:

```powershell
$action = New-ScheduledTaskAction -Execute "$PWD\scripts\advance_example_company.bat"
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 6am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable
Register-ScheduledTask -TaskName "Sunstone example company weekly advance" -Action $action -Trigger $trigger -Settings $settings -Description "Adds the example company's latest complete week and loads it."
```

Run it from the repository folder. `Unregister-ScheduledTask "Sunstone example company weekly
advance"` removes it. A missed week is caught up the next time it runs.

## 6. Mechanics settled while building

- **History is made by the same weekly simulation.** It starts eight weeks before
  1 November 2025 as a warm-up, so the first week of real data already has open deals, open
  tickets and customers part-way through their year; records before 1 November 2025 are not
  written. This is the usual "burn-in" of a simulation.
- **A week's files hold what was created or changed that week**, as a system's export of
  modified records would: a work item appears in the week it is completed; a deal appears when
  it is created and again when it is won or lost; a customer appears again when they renew or
  cancel. Each record has its ID, so a later version replaces an earlier one.
- **Loading reuses what exists.** The weeks are assembled into whole tables (the latest version
  of each record), written to `data/prepared/synthetic/` and recorded as a transformation of the
  weekly files, then loaded by the existing `example load`, including the bill as FOCUS 1.2.
- **The AI period continues** past October 2026. Trends that were defined for six months level
  off: the improving use case's adoption stays at its full rate, the declining one's rework stays
  at its worst.
- **The use case catalogue and the value-driver settings move** into
  `src/sunstone/company_simulation/`, since they describe the company the simulation produces;
  the dashboard's calculations import them from there.

## 7. Decisions

| # | Question | Decided |
|---|---|---|
| 1 | The existing twelve months were made without these patterns: no weekday shape, holidays or business hours. Keep them, so the patterns start in November? Or regenerate the history once with the new weekly simulation (old files kept on disk), and only add weeks after that? | Regenerate once. Otherwise every chart shows a change of behaviour on 1 November that is an artefact of the generator, not of the company. |
| 2 | Data quality flaws real sources have (missing fields, duplicates, records corrected later): include them? | Not yet. Add them in a later phase at small, recorded rates, once weekly generation is stable, so checks and dashboards can be taught to find them. |
| 3 | The company's story from here: steady, or with events such as a new hire, a model price change, or a new use case? | Steady, with the calendar, for now. Events can be added later as dated entries in the parameters. |
| 4 | Running it: a Windows scheduled task each Monday morning, or by hand? | A scheduled task, set up by you or by me with your approval, running `sunstone example advance`. |
