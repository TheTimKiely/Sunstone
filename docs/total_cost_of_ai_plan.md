# Plan: show the total cost of AI

Status: approved (2026-12-06) with the recommended decisions. Seats nobody uses are left for
the later optimization work; the plan adds cost categories and says where each cost comes from.
Phases 1 to 4 built (2026-12-06). On the data through the week ending 29 November 2026 the
total cost of AI is $38,418 (estimated in section 6 at about $38,200), and the use cases
together cost $3,368 more than they saved (estimated at about $3,200).

## 1. Why

The dashboard's first answer says "We spent $18,588 on AI (billed cost)". That is only the AI
vendor's bill. Running AI costs more than the bill:

- **Cloud services that support AI.** A use case that calls a model also needs other cloud
  services around it: functions that call the model, storage, queues and logs. The real email
  workload has these, and the allocation rules already assign them to ticket reply drafting.
  They are not counted as AI because they are not AI services by name.
- **People's time.** Someone has to learn the tools, set up and look after each use case, and
  manage the seats and the vendor. None of that time is in the data today.

The FinOps Foundation calls the whole amount the **total cost of AI** and says people's time is
its largest and least visible part
([Total Cost of AI](https://www.finops.org/wg/total-cost-of-ai-tca/)). Question 3 ("Is it
paying for itself?") compares savings with the bill only, so it makes AI look better than it is.

This work reports every AI cost. Finding waste, such as seats nobody uses, comes later, with the
work on usage and optimization.

## 2. What today's $18,588 is made of

May to November 2026, billed cost:

| Part | Amount | Where it comes from |
|---|---|---|
| AI seats | $3,080.00 | 70 monthly seat charges from the AI vendor, one per person per month |
| AI model usage | $15,507.69 | 2,620 daily usage charges from the AI vendor's model API |
| Your real AWS and Google Cloud AI usage | under 5 cents | Amazon Bedrock and Vertex AI; AWS credits cancel the Bedrock usage |

All of it is from the AI vendor's bill, so it is all billed cost. Nothing else is counted.

## 3. What the total cost of AI adds

The FinOps Foundation splits the total cost of AI into five parts. This table maps each to
Sunstone.

| FinOps Foundation part | In plain words | In Sunstone today | This plan |
|---|---|---|---|
| Direct consumption or capacity | Seats and model usage | $18,588 (AI spend) | No change |
| Shared infrastructure, and each product's own use-case infrastructure (the paper's step 2) | Cloud services that support AI | Real workloads only, about $0 so far; none in the example company | Count every charge allocated to an AI use case. Add a small amount to the example company |
| Platform labor | Training, rules for using AI, managing seats and the vendor | Not in the data | Add to the example company's timesheets |
| Each product's delivery labor (the paper's step 2) | Building and looking after each use case | Not in the data | Add to the example company's Jira, naming the use case |
| Platform-provision costs | Fine-tuning, model licenses, company-wide data stores for AI | None | Nothing to add; the example company buys these from the vendor |
| Idle and committed waste | Seats nobody used, unused commitments | Not measured | Not in this work. It belongs to the later work on usage and optimization. The cost of an unused seat is still counted, as part of AI seats |

Two things are left out, and the dashboard will say so:

- **Time people spend working with AI.** The hours saved already subtract the time spent
  checking and fixing AI output, so counting it here would count it twice. The FinOps
  Foundation paper does not mention it.
- **One-time outside purchases**, such as a consultant to set up a use case. The FinOps
  Foundation paper does not mention them, and the example company has none (decision 6).

## 4. Cost categories

A **cost category** says what the money paid for. Every amount in the total cost of AI belongs
to exactly one category, and each category is measured with one cost type:

| Cost category | Cost type | What it covers |
|---|---|---|
| AI seats | Billed cost | Monthly seat charges from the AI vendor |
| AI model usage | Billed cost | Charges for each request to the AI vendor's model API |
| Cloud services that support AI | Billed cost | Cloud charges allocated to an AI use case that are not AI services themselves |
| Staff time: training | Staff cost | Hours spent learning the AI tools |
| Staff time: looking after the AI tools | Staff cost | Hours spent on seats, the vendor, rules for use and checking the AI bill |
| Staff time: building and looking after use cases | Staff cost | Hours spent setting up, connecting, fixing and improving each use case |

Staff cost is hours times the person's hourly cost (pay, benefits and overhead), the same way
"staff time saved" is valued today.

The category is a new level of breakdown. The total cost of AI splits into cost categories, and
each category splits by team and by use case:

- **Question 1's chart** becomes the total cost of AI by month, colored by cost category.
- **The Spend page** shows a table of cost category by team, a table of cost category by use
  case, and a chart of each team's total cost of AI by cost category. The existing view of AI
  spend by team stays.

A cost category is not the same as a cost type (billed cost, staff cost), nor FOCUS's
`ChargeCategory` (usage, purchase, credit, tax, adjustment).

## 5. Where each cost comes from

We do not need a new source system. The example company already has the sources a real company
would use for almost every category, including Jira:

| Cost category | Where a real company gets it | The example company today | What to add |
|---|---|---|---|
| AI seats, AI model usage | The AI vendor's bill | Have it | Nothing |
| Cloud services that support AI | The cloud bill (AWS and Google Cloud FOCUS exports), with tags and allocation rules | Real workloads have it. The example company's cloud bill has no AI-supporting services | Charges in the example company's existing cloud bill, each tagged with its use case |
| Staff time: building and looking after use cases | Work tracking, such as Jira: an issue for each piece of AI work, under the use case it is for, with hours logged | Engineering and Finance Operations already log their work in Jira | Jira issues for AI work, each naming its use case |
| Staff time: training | A learning management system, or timesheets with a training code | Everyone fills in a weekly timesheet | A timesheet line on a new time code, AI training (PRJ-AI-01) |
| Staff time: looking after the AI tools | Timesheets, or a share of someone's role | Everyone fills in a weekly timesheet | A timesheet line on a new time code, Looking after the AI tools (PRJ-AI-02) |
| Each person's hourly cost | HR and payroll | Have it | Nothing |

Training and looking after the tools go on timesheets, not Jira, for two reasons. Sales,
Marketing and Support do not use Jira. And every Jira issue in Sunstone must name a use case,
while this work is for all of them.

Each hour is read from one place only, so nothing is counted twice: engineering's AI work from
Jira, training and looking after the tools from timesheets.

## 6. What the dashboard would say

With the recommended decisions in section 10, and the estimated amounts in section 7:

| Question | Today | After |
|---|---|---|
| 1. How much are we spending on AI? | We spent $18,588 on AI (billed cost) from May to November 2026. | The total cost of AI from May to November 2026 was about $38,200: $18,588 billed by the AI vendor, about $1,000 of cloud services that support AI (billed cost), and about $18,600 of staff time spent on AI (staff cost). |
| 3. Is it paying for itself? | Together they saved $16,463 more than the AI cost. | Together they cost about $3,200 more than they saved, once staff time and supporting cloud services are counted. |

Each use case's verdict would also move towards "costs more than it saves". Which ones change
depends on how much staff time each use case takes, so I cannot say until it is built.

The other answers do not change: the work done, the hours saved, the cash saved and the sales
and renewal effects come from separate parts of the simulation, which this plan does not touch.

## 7. The amounts to add to the example company

Every amount below is an estimate before building: the simulation draws the real hours at
random around these values. The average hourly cost is $66.10.

| Cost category | Recommended value | Source | About |
|---|---|---|---|
| Staff time: training | 5 hours per person, in the first 4 weeks of AI use | BCG, [*AI at Work 2025*](https://www.bcg.com/publications/2025/ai-at-work-momentum-builds-but-gaps-remain): people with at least 5 hours of training are much more likely to use AI regularly | $3,300 |
| Staff time: looking after the AI tools | 1 hour a week, by Finance Operations | Assumption | $1,900 |
| Staff time: building and looking after use cases | 10 hours a week across the two engineers for the first 8 weeks, then 3 hours a week | Assumption. Vendor guides quote a fifth to half of one engineer for API-based AI; this is less, because the company has ten people | $13,400 |
| Cloud services that support AI: a search index and logs | About $150 a month in all | Assumption | $1,000 |

Staff time on AI comes out of the normal working week, not on top of it. Each person's weekly
hours stay the same, so the ledger's labor expense does not change. The cloud services do add
to the ledger's cloud and AI expense, by about $1,000.

## 8. What changes

- **Data we already have (no simulation change):**
  - `company_tables.py` passes each charge's use case through to the dashboard
    (`v_cost_allocated` already has it; today it is dropped).
  - A new rule, now in `total_cost_of_ai.py`: **cloud services that support AI** are charges that
    are not AI services but are allocated to an AI use case. Billed cost.
  - Where credits reduce AI usage, the Spend page notes how much (billed cost stays the
    measure).
- **The simulation:**
  - Jira issues for AI work: new issue types for building a use case and looking after one,
    each naming its use case and carrying that use case's project, logged by the engineers in
    their own Jira project (AI-1, AI-2, ...). They are kept out of the pieces of work and the
    hours saved, and a check confirms the hours saved do not change. They load into a new
    table, `fact_ai_work_item` (`sql/014_ai_work_items.sql`).
  - Two new time codes (projects), one per kind of work, the way a real timesheet keeps them
    apart: AI training (PRJ-AI-01) and Looking after the AI tools (PRJ-AI-02). A person's week
    can now have more than one timesheet line: the usual project and the AI time codes. The
    check "one entry per person per week" becomes "one entry per person and project per week".
    No timesheet database change is needed for this.
  - The supporting cloud services are added to the example company's cloud bill, tagged with
    their use case.
  - The values in section 7 go in `parameters.toml`, each with its source or marked as an
    assumption.
  - Each draws from its own random stream, so no other random number moves: the work, the
    deals and the renewals stay exactly as they are. Only four things change: the Jira issues
    (the new AI work), the timesheets (split lines), the cloud bill (the new charges), and the
    ledger's cloud and AI expense.
  - The history is simulated again with the same seed (20261143), with the old files kept on
    disk as before. A check confirms every other table is identical.
- **The answers:**
  - One new rule gives the total cost of AI by cost category, team, use case and month. Every
    page reads it; none recalculates it.
  - Question 1 gives the total cost of AI, with the chart by cost category.
  - Question 3 subtracts the total cost of AI (decision 2).
  - Shared costs (training, looking after the tools, and cloud services not tied to one use
    case) are spread across use cases (decision 3). Building and looking after a use case, and
    cloud services tagged with one, go straight to that use case.
  - The Use cases page shows each use case's cost by cost category.
  - How we worked this out explains the cost categories, where each comes from, what is left
    out, and how shared costs are spread.
- **Tests:** small hand-checkable tests for the new rules (cost categories, supporting cloud
  services, spreading shared costs), the timesheet split and the Jira AI work; update the
  answer sentences and the test fixture.
- **Docs:** `docs/DASHBOARD.md`, the glossary (total cost of AI, cost category, staff time on
  AI, cloud services that support AI), the decision record
  `docs/decisions/use_cases_and_value_rules.md`, `docs/HOW_TO_READ_THE_DASHBOARD.md` and the
  example company section of `docs/DATA_FLOW_WALKTHROUGH.md`. The Word documents stay yours.

## 9. Phases

Each phase ends with the tests passing, a check in the browser, and a commit to main.

1. **From the data we have (built).** Cloud services that support AI and the credits note, on
   the Spend page only. The answers do not change yet.
2. **Staff time and supporting cloud services in the simulation (built).** The Jira AI work,
   the timesheet split, the new parameters, and the history simulated again with a check that
   nothing else moved.
3. **The answers (built).** The total cost of AI by cost category, questions 1 and 3, the
   Spend and Use cases pages, and How we worked this out.
4. **The docs (built).**

## 10. Decisions

1. **The name: "total cost of AI"**, the FinOps Foundation's term. "AI spend" keeps its
   meaning (the AI vendor's bill), so it becomes the first two cost categories of the total.
   Recommended.
2. **Question 3 subtracts the total cost of AI**, not just the bill. Recommended: savings
   minus only the bill leaves out half the cost. The other choice keeps question 3 as it is and
   shows the total only in question 1.
3. **Shared costs are spread across use cases by their share of AI spend**: a use case with a
   tenth of the AI vendor bill takes a tenth of the shared costs. This is close to the FinOps
   Foundation's method, which charges each product a rate per unit of AI use (such as a
   million tokens or a seat-month) that already includes the shared costs. Recommended. The
   other choices: split equally, or leave shared costs out of each use case and subtract them
   only from the "together" figure.
4. **Add a small amount of supporting cloud services to the example company.** Recommended:
   otherwise that category is always about $0, and the dashboard never shows it working.
5. **How much staff time to simulate.** This is the biggest choice, because it can turn
   question 3's "together" figure from saving to costing:

   | Choice | Engineering time on the use cases | Staff time on AI | Total cost of AI | Question 3 would say |
   |---|---|---|---|---|
   | Lighter | 6 hours a week for 8 weeks, then 2 | about $13,600 | about $33,300 | Together they saved about $1,800 more than all of AI cost. |
   | Middle (recommended) | 10 hours a week for 8 weeks, then 3 | about $18,600 | about $38,200 | Together they cost about $3,200 more than they saved. |
   | Heavier | 8 hours a week all along (a fifth of one engineer) | about $27,200 | about $46,800 | Together they cost about $11,800 more than they saved. |

   All three keep 5 hours of training each and 1 hour a week of looking after the tools.
   Middle is recommended because it fits a ten-person company that builds a few integrations
   and then maintains them; it is a choice about realism, not about the answer it gives.
6. **Leave out one-time outside purchases**, and say so on How we worked this out.
   Recommended: the FinOps Foundation paper does not mention them, and there are none in the
   data.
7. **Where staff time comes from: Jira for building and looking after use cases, timesheets
   for training and looking after the tools** (section 5). Recommended: both sources already
   exist, and this is where a real company would find the hours. The other choices: everything
   on timesheets (simpler, but a real engineering team tracks this work in Jira), or a new
   learning management system for training (most realistic, but a new source to build and load
   for one cost category).
