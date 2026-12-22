# How to read and explain the AI spend dashboard

The dashboard answers five plain questions about the company's AI, in this order:

1. How much are we spending on AI?
2. What is it doing for us?
3. Is it paying for itself?
4. Has it saved real money yet?
5. Is it helping sales and keeping customers?

The **Summary** page answers each one in a sentence, with one chart. Four more pages show
the detail behind those sentences, and **Contracts** holds what your vendors' contracts say you pay. This guide covers how to read each answer, how to explain
the whole dashboard in two minutes, and a path for learning how each number is made.

**One caution first.** Almost everything you see is the example company: a made-up company of
10 people in 5 teams, simulated a week at a time, with AI's effects assigned at random. Your real
AWS and Google Cloud bills are in the data too, but they cover November 2026 only and come to
$0.00 of billed cost after credits.

The figures quoted below are from the data through the week ending 29 November 2026. The weekly
run adds a week every Monday, so the figures you see will differ a little.

Start the dashboard with `scripts\run_ai_value_explorer.bat` and open http://127.0.0.1:8504
([DASHBOARD.md](DASHBOARD.md) says how to load the data first).

## The five answers, one at a time

### 1. How much are we spending on AI?

> The total cost of AI from May to November 2026 was **$38,418**, about **$5,488** a month:
> **$18,588** of AI seats and model usage (billed cost), **$1,070** of cloud services that
> support AI (billed cost), and **$18,761** of staff time on AI (staff cost).

- **What it means:** everything the company pays to have AI, which the FinOps Foundation calls
  the **total cost of AI**. It has three parts:
  - **AI seats and model usage:** the AI vendor's bill, also called **AI spend**. A seat is a
    monthly subscription for each person; model usage is paid by the request.
  - **Cloud services that support AI:** the other cloud services a use case runs on, such as a
    search index and logs. They are not AI services, but they would not be there without AI.
  - **Staff time on AI:** hours spent learning the tools (training), looking after them (seats,
    the vendor, rules for use), and building and looking after each use case.
- **Two cost types, one total.** The first two parts are **billed cost**, what appears on the
  invoice. Staff time is **staff cost**: the hours times what each person costs per hour (pay,
  benefits and overhead). Both are money the company spends, so they add up; the sentence says
  which part is which.
- **Cost categories.** The chart splits each month into six **cost categories**: what the money
  paid for. Staff time is three of them: training, looking after the AI tools, and building and
  looking after use cases. A cost category is not a cost type.
- **What it leaves out:** the time spent working with AI (question 2's hours saved already
  subtract it, so counting it here would count it twice), one-time outside purchases (there are
  none), and the rest of the cloud bill.
- **Where to look deeper:** the **Spend** page, the only page with filters (months, teams and
  providers). It shows the total cost of AI by team and by use case, split into cost
  categories, and answers "who pays for it, and is it growing?". It calls teams "divisions".
  Click a team's bar in its AI spend chart to see that team's total cost of AI by cost
  category.

### 2. What is it doing for us?

> AI helped finish **2,238** pieces of work and saved about **448 hours** of staff time.

- **A piece of work** is one finished task that met the quality bar: a ticket resolved, a
  proposal sent, an invoice checked. Work that was abandoned is not a piece of work, but its
  hours still count, and so does any redoing.
- **Hours saved** compares the work done with AI against its **comparison group**: the same kind
  of work, in the same months, done without AI. For most kinds of work, 1 task in 5 is done
  without AI on purpose, so there is something to compare against.
- **An example:** a support ticket takes 1.03 hours without AI and 0.80 hours with it, so each
  ticket done with AI saved 0.23 hours. Over 546 tickets, that is about 126 hours.
- **A bar below zero** means the work took longer with AI. Finance Operations shows −86 hours:
  account reconciliation matching took longer with AI than without.
- **What it does not mean:** that anyone went home early, or that money was saved. Saved time
  becomes money only when spending changes, which is question 4.

### 3. Is it paying for itself?

> Of our 10 AI use cases, **1** clearly pays for itself, **2** likely pay for themselves, **3**
> clearly cost more than they save, **1** likely costs more than it saves, and for **3** it is
> too early to tell. Together they cost **$3,368** more than they saved, once the total cost of
> AI is counted.

- **A use case** is one way a team uses AI, such as ticket reply drafting. Each team has two.
- For each use case the dashboard works out **savings minus the total cost of AI**:
  - the hours saved, valued at what those people cost per hour (pay, benefits and overhead);
  - plus any **other savings**: payment errors caught in invoice checking, and rework avoided by
    catching defects in code review;
  - minus the use case's total cost of AI (question 1's three parts).
- **Each use case's total cost of AI:**
  - What a source ties to the use case goes straight to it: the AI model usage on its work, the
    cloud services tagged with it, and the Jira issues for building and looking after it.
  - The AI seats are split by each use case's share of AI requests.
  - The rest is **shared**: training, looking after the AI tools, and cloud services not tied to
    one use case. Each use case takes a share by its share of AI spend, so a use case with a
    tenth of the AI vendor's bill takes a tenth of the shared costs.
- **How sure:** the comparison groups are small, so chance matters. The dashboard runs the
  comparison again 2,000 times, each time drawing the work at random from what we have, and
  counts how often the answer comes out the same way.
  - At least 95 out of 100 re-runs agree: **clear**.
  - At least 75 out of 100: **likely**.
  - Fewer: **too early to tell**.
- **The verdict** puts the two together: pays for itself, or costs more than it saves, when that
  is clear or likely; otherwise too early to tell.
- **What it does not mean:** that the company lost $3,368 of cash. Savings are the value of the
  time saved, and question 4 checks how much of that reached the budget. About half the total
  cost of AI is paid out on the bills; the other half is staff time, valued the same way as the
  time saved.
- **Before staff time and supporting cloud were counted,** the same use cases showed $16,463
  more saved than the AI vendor's bill. The bill is about half the total cost of AI.
- **Where to look deeper:** the **Use cases** page, one row per use case. Choose a row to see that
  use case's cost per piece of work, month by month, with AI and without, and its total cost of
  AI by cost category.

### 4. Has it saved real money yet?

> Overtime and contractor spend is **$3,426** lower than before AI.

- **What it means:** how much less each team spent on overtime and contractors than in its
  average month before AI, plus any planned hire that turned out not to be needed. It is shown
  by team, because each team has one overtime and contractor budget that both its use cases
  share.
- **How it relates to question 3:** question 3 puts a value on the time saved; question 4
  checks whether spending actually fell. The gap between the two is time saved that went into
  other work. That is normal: freed-up time becomes money only when the company spends less.
- **What it does not mean:** proof that AI caused it. Busy seasons and people leaving move
  overtime too.

### 5. Is it helping sales and keeping customers?

> About **16 more customers renewed** than we would expect without AI (88% renewed with AI
> support, 79% without; 189 and 48 customers). That is likely, but not yet clear.
>
> Deals worked with AI tools were won **27%** of the time, against **32%** with none (139 and 19
> deals): about 7 fewer won than expected without AI. It is too early to tell.

- **Renewals** compare customers whose support used AI with a comparison group of customers
  whose support did not: 88 out of every 100 renewed with AI, 79 out of every 100 without.
- **Deals** compare deals worked with at least one of the three sales tools (lead scoring,
  proposal drafting, follow-up drafting) against deals worked with none.
- **Read the group sizes before the rates.** Only 48 customers and 19 deals had no AI, and
  groups that small swing a lot by chance. The example company is built so that AI helps
  renewals only a little: about 3 or 4 more out of every 100. The dashboard sees about 9 more
  out of every 100, because the 48 customers without AI happened to renew less than usual. That
  is why every answer says how sure it is.
- These are **never added** to the savings in question 3: sales and renewals have many causes,
  and AI is only one of them.
- **Where to look deeper:** the **Sales and renewals** page gives each outcome in dollars (a
  year of margin) and a range, for example "in 9 in 10 re-runs, anywhere from 3 fewer to 36 more
  customers renewed".

## Explain it in two minutes

Read the five answers in order, then say what you would do. With the current data:

> "AI costs us about $5,500 a month, all costs counted: about half is the AI vendor's bill, and
> half is our own people's time learning the tools, looking after them and building the use
> cases. It helped finish about 2,200 pieces of work and saved about 450 hours of staff time.
> Valued at what our people cost, the savings fall about $3,400 short of the total cost of AI,
> and it is uneven: three use cases pay for themselves, four cost more than they save, and
> three are too early to call. Some of it has reached the budget: overtime and contractor spend
> is $3,400 lower than before AI. On sales and renewals it is too early to tell, because the
> groups without AI are still small."

Then say what each verdict points to:

- **Pays for itself:** keep it, and consider giving it to more people.
- **Costs more than it saves:** find out why on the Use cases page (slower work, expensive
  usage, or a lot of engineering time?), then fix it or stop it.
- **Too early to tell:** keep measuring, and don't decide yet.

## The pages

- **Summary:** the five answers. It has no filters: it covers the whole company and every
  provider since AI started in May 2026.
- **Spend:** question 1 in detail, with filters in the sidebar for months, teams and providers.
  - AI spend by team or project. Click a bar to drill down: a chart opens beneath it. Click the
    bar again to close the chart. What it shows depends on "Spend includes":
    - **AI only:** that team's or project's total cost of AI, one column per cost category. AI
      seats and AI model usage are the bar you clicked; the other columns (cloud services that
      support AI, staff time) are the rest of what AI costs it.
    - **Cloud and AI:** what the bar you clicked is made of, one column per kind of spend: AI
      seats, AI model usage, cloud services that support AI, and other cloud, all billed cost.
      The columns add up to the bar. They count only the charges in that bar, with no share of
      costs that all use cases share, so cloud services that support AI can differ from the
      total cost of AI. The Untagged bar can be broken down too.
  - The total cost of AI by team and by use case, split into cost categories: a chart and two
    tables.
  - "Group by" team (division) or project.
  - "Spend includes" AI only, or cloud and AI.
  - "Cost basis" is billed cost or usage before credits.
  - Its other charts show spend by month (AI and the rest of the cloud bill), spend by service,
    and the cloud services that support AI.
- **Use cases:** questions 2 and 3 for each use case. Choose a row to see that use case by
  month, and its total cost of AI by cost category.
- **Sales and renewals:** question 5 in full. It shows each group's size and rate, the range,
  the dollars, and how each outcome is shared between the use cases behind it.
- **Contracts:** which contracts you have, when each ends, and what each says you pay.
  - The sentence at the top counts only approved contracts, and names the next one to end.
  - **Not read yet** means no model has read it. **Needs your check** means a model has, and nobody
    has approved it. **Approved with changes waiting** means the approved version still applies.
  - Open a contract to see each fact beside the words it came from.
  - There is no total of contract values: contracts differ in length, currency and what they cover.
  - It does not say yet whether a bill matches its contract.
- **How we worked this out:** every rule in plain words, and two ways to split the AI seats.
  It also shows where the data comes from:
  - each billing month's data status;
  - how much spend is allocated to a team;
  - which file each table was loaded from;
  - the SQL that reads each table.

On most pages, **SQL behind this view** shows the query, which you can run yourself, and an
expander at the bottom shows the rows behind the page.

## A path in, one sitting at a time

### 1. Start from the answers (30 minutes)

Open the Summary page. For each of the five answers, write down in your own words what you think
it means. Then open **How we worked this out** and read "The rules, in plain words". The
differences between what you wrote and the rules are your reading list.

### 2. Follow one piece of work (45 minutes)

This shows how questions 2 and 3 are made. Take ticket reply drafting (`UC-SUPPORT-01`), and run
this in your SQL client:

```sql
-- Ticket reply drafting (UC-SUPPORT-01): hours and staff cost per piece of work,
-- with AI and in the comparison group.
WITH task_hours AS (
    -- Every task, with the hourly cost of the person who did it. A redoing record
    -- (rework_of_task_id is set) belongs to the original task's piece of work.
    SELECT
        coalesce(task.rework_of_task_id, task.task_id) AS piece_of_work_id,
        coalesce(task.hands_on_hours, 0) AS hands_on_hours,
        coalesce(task.hands_on_hours, 0) * person.loaded_hourly_rate AS staff_cost_usd
    FROM sunstone.fact_task AS task
    JOIN sunstone.dim_person AS person
        ON person.person_id = task.person_id
),
piece_of_work AS (
    SELECT
        original.task_id,
        original.assignment_group,
        -- A piece of work is finished and met the quality bar, first time or after redoing.
        original.quality_status IN ('first_time', 'after_rework') AS is_finished,
        sum(task_hours.hands_on_hours) AS hands_on_hours,
        sum(task_hours.staff_cost_usd) AS staff_cost_usd
    FROM sunstone.fact_task AS original
    JOIN task_hours
        ON task_hours.piece_of_work_id = original.task_id
    WHERE original.use_case_id = 'UC-SUPPORT-01'
      AND original.measurement_period = 'ai_period'
      AND original.rework_of_task_id IS NULL
    GROUP BY original.task_id, original.assignment_group, original.quality_status
)
-- Abandoned and unfinished work adds its hours but is not counted as a piece of work.
SELECT
    assignment_group,
    count(*) FILTER (WHERE is_finished) AS pieces_of_work,
    round(sum(hands_on_hours) / count(*) FILTER (WHERE is_finished), 2) AS hours_per_piece,
    round(sum(staff_cost_usd) / count(*) FILTER (WHERE is_finished), 2)
        AS staff_cost_per_piece_usd
FROM piece_of_work
GROUP BY assignment_group
ORDER BY assignment_group;
```

You get two rows. `ai_supported` is the work done with AI; `holdout` is the comparison group:

| Group | Pieces of work | Hours per piece | Staff cost per piece |
| --- | --- | --- | --- |
| `ai_supported` | 546 | 0.80 | $36.33 |
| `holdout` | 104 | 1.03 | $46.75 |

Now do the dashboard's arithmetic by hand:

- **Hours saved:** (1.03 − 0.80) hours × 546 pieces ≈ 126 hours.
- **Staff time saved:** ($46.75 − $36.33) × 546 ≈ $5,685.
- **Savings minus the total cost of AI:** $5,685, minus the use case's total cost of AI of
  $8,379, ≈ −$2,693.

Then find ticket reply drafting on the **Use cases** page. It shows the same 0.80 and 1.03
hours, the same 546 and 104 pieces of work, and −$2,693. It says "likely costs more than it
saves": 93 out of 100 re-runs agree, short of the 95 needed for "clear".

Choose its row to see where the $8,379 comes from:

| Cost category | Amount | How it reaches this use case |
| --- | --- | --- |
| AI seats | $430 | The seats' cost, split by each use case's share of AI requests |
| AI model usage | $4,256 | The vendor's usage charges, split by the AI requests on this use case's tasks |
| Cloud services that support AI | $586 | Its own search index ($532.50) and logs ($53.33), tagged with the use case |
| Staff time: training | $833 | Shared: a quarter of all training, its share of AI spend |
| Staff time: looking after the AI tools | $449 | Shared, the same way |
| Staff time: building and looking after use cases | $1,825 | The Jira issues for this use case |

The first two rows, $4,686, are its AI spend. Its share of AI spend is $4,686 out of $18,588,
about a quarter, so it takes about a quarter of the shared costs. To see the Jira hours behind
the last row:

```sql
-- Ticket reply drafting (UC-SUPPORT-01): the engineers' Jira time on it, at staff cost.
SELECT
    work.work_type,
    count(*) AS jira_issues,
    sum(work.hours_worked) AS hours,
    sum(work.hours_worked * person.loaded_hourly_rate) AS staff_cost_usd
FROM sunstone.fact_ai_work_item AS work
JOIN sunstone.dim_person AS person
    ON person.person_id = work.person_id
WHERE work.use_case_id = 'UC-SUPPORT-01'
GROUP BY work.work_type
ORDER BY work.work_type;
```

It returns 3 issues of building the use case (14.5 hours, $1,276) and 5 of looking after it
(6 hours, $549).

Before staff time and supporting cloud were counted, this use case showed about $1,000 more
saved than its AI spend, and it was too early to tell. Counting every cost of AI turned it to
"likely costs more than it saves".

### 3. Follow one real dollar (30 minutes)

Your Kimi K3.1 experiment on Amazon Bedrock is the clearest real example:

```sql
-- The Kimi K3.1 experiment on Amazon Bedrock: each charge, and the team it was allocated to.
SELECT
    charge_category,
    resource_id,
    billing_period_start,
    billed_cost,
    allocation_method,
    division_id,
    allocation_rule_id
FROM sunstone.v_cost_allocated
WHERE service_name = 'Amazon Bedrock Service'
ORDER BY charge_category, billed_cost;
```

You will see six charges, all in November 2026:

- **Three usage charges**, about 4 cents in all, whose resource ID ends in `kimi-k3.1`. They are
  allocated to Engineering (`DIV-ENG`) by the allocation rule `aws-bedrock-kimi-experiments`
  in `src/sunstone/config/allocation_rules.toml`.
- **Three credits** that cancel them exactly. A credit has no resource ID, so the rule does not
  match it, and it is left Untagged.

So the billed cost comes to $0.00, while usage before credits is about 4 cents. That is why the
Spend page offers both cost bases.

Then follow the charge back to where it came from. On **How we worked this out**, under "Where
the data comes from":

1. Choose the billing month **November 2026** to see that month's data status and how much of
   its spend is allocated to a team.
2. Under "Where each table's data came from", choose `sunstone.fact_cost` and find the file
   `data/prepared/aws/2026-11/aws-focus_2026-11_...csv` (394 rows). It was made from the raw
   download in `data/raw/aws/2026-11/`, which came from your AWS Data Exports FOCUS export.

### 4. Read why the rules are what they are (1 hour)

- [`docs/glossary.md`](glossary.md): every word the dashboard uses, in plain English. Keep it
  open while you read.
- [`docs/decisions/use_cases_and_value_rules.md`](decisions/use_cases_and_value_rules.md): the
  decisions behind each use case. The dated sections at the end say what changed and why.
- [`docs/total_cost_of_ai_plan.md`](total_cost_of_ai_plan.md): why the dashboard counts the
  total cost of AI, where each cost comes from, and how the amounts were chosen.
- [`docs/dashboard_five_questions_plan.md`](dashboard_five_questions_plan.md), section 1: why
  the dashboard was rebuilt around five questions.
- `AI Value Explorer Interpretation Guide.docx` in `src/workloads/metrics_dashboard/docs/`: your
  own guide. It was written for the earlier dashboard, so its terms (such as "value captured")
  and page names no longer appear.

### 5. Then the plumbing, only as you need it

- [`docs/DASHBOARD.md`](DASHBOARD.md): the pages, the rules in short, and where the data comes
  from.
- [`docs/DATA_FLOW_WALKTHROUGH.md`](DATA_FLOW_WALKTHROUGH.md): from the provider to the table,
  step by step.
- [`docs/ALLOCATION.md`](ALLOCATION.md) and [`docs/TAGGING_GUIDE.md`](TAGGING_GUIDE.md): how
  spend reaches a team.
- [`docs/weekly_synthetic_data_plan.md`](weekly_synthetic_data_plan.md): how the example company
  is made, and how far to trust it.

## Who in an organization would use it, and for what

- **CFO or FinOps lead:** Summary and Use cases. The verdicts say which use cases to scale,
  fix or stop, and question 4 shows whether the savings are reaching the budget.
- **Team heads:** Spend, filtered to their team, and their two rows on Use cases. Is our total
  cost of AI growing faster than the work it helps with, and how much of it is our own time?
- **Sales and Support leaders:** Sales and renewals, reading the group sizes and "how sure"
  before trusting a rate.
- **Engineering or platform owners:** allocation coverage on How we worked this out. Spend that
  is not tied to a team is a gap they close by tagging resources (see the tagging guide).
- **Auditors or analysts:** the provenance on How we worked this out, and the SQL behind each
  view. Any figure on a slide can be traced to the file it came from.
