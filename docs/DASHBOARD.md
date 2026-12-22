# The AI spend dashboard: what we get for it

Sunstone's dashboard answers five plain questions about the company's AI, in this order:

1. How much are we spending on AI?
2. What is it doing for us?
3. Is it paying for itself?
4. Has it saved real money yet?
5. Is it helping sales and keeping customers?

Each answer is one sentence, worked out by one rule. A sixth page, **Contracts**, holds what your
vendors' contracts say you pay. The dashboard reads only PostgreSQL; nothing on a page is read
from a file. Contracts is also the only page that saves anything. The words it uses (piece of work, comparison group, hours saved, how sure
and the rest) mean the same everywhere, and each has an entry in [the glossary](glossary.md).

## Start it

Load the data first, in this order:

```powershell
sunstone db init
sunstone example advance
sunstone billing download aws
sunstone billing download gcp
sunstone allocation load-rules
sunstone provenance load
```

Then start the dashboard:

```powershell
scripts\run_ai_value_explorer.bat
```

and open http://127.0.0.1:8504.

The code is in `src/workloads/metrics_dashboard/`:

- `ai_value_dashboard.py` sets up the pages;
- `app_pages/` holds one file per page, and each page only lays out its answers;
- `answers.py` puts the rules' results together and words them;
- `contracts_in_words.py` words the Contracts page's answers;
- `dashboard_data.py` reads the data and caches it.

The rules themselves are in `src/sunstone/metric_core/`, where the MCP server uses them too:

- `value_calculations.py` holds every rule behind the answers, each defined once;
- `total_cost_of_ai.py` holds the rule for what AI costs: its cost categories, where each
  comes from, and each use case's share.

## The pages

| Page | Answers | What is on it |
| --- | --- | --- |
| **Summary** | All five | The five questions, one sentence and one chart each. Its first line names the period, the providers and when the data was last loaded ("data as of"). Question 1's chart is the total cost of AI by month, coloured by cost category. Cash saved has a table by month beneath its chart |
| **Spend** | 1, in detail | AI spend by team or project, where clicking a bar drills down: with AI only, into that team's or project's total cost of AI by cost category; with cloud and AI, into what the bar is made of (AI seats, AI model usage, cloud services that support AI, other cloud, billed cost); the total cost of AI by team and by use case, each split by cost category, with a chart by team; AI and other cloud spend by month and provider; spend by service; cloud services that support AI. Cost basis for the bill views: billed cost, or usage before credits |
| **Use cases** | 2 and 3, in detail | One row per use case: pieces of work with and without AI, hours saved, staff time saved, other savings, AI spend, the total cost of AI, savings minus the total cost of AI, the verdict and how sure. Choosing a row shows that use case in words, its cost per piece of work by month, with AI and without, and its total cost of AI by cost category |
| **Sales and renewals** | 5, in detail | Renewals and deals won: each group's size and rate, the extra customers or deals, a year of their margin, the range of the answer, and how each outcome is shared between the use cases that fed it |
| **Contracts** | None | How many contracts are approved and which ends next; one row per contract, with its status, end date and who checked it. Opening one shows its facts beside its text. See [Contracts](#contracts) |
| **How we worked this out** | None | Every rule in plain words; the total cost of AI by cost category, with where each comes from and how a use case gets it; the AI seat split by AI requests next to an equal split; for a billing month, its data status, cost by provider and charge category, usage before credits by service, Bedrock calls and tokens, and allocation coverage; where each table's data came from; each table with the SQL that reads it |

Every chart and table of spend or value states its cost type, its months and its providers. Each
page except Contracts and How we worked this out has an expander with the SQL that read its data, which you can run
yourself; Spend, Use cases and Sales and renewals also show the rows behind them. How we
worked this out shows every table with its SQL.

## What each page covers

**The answers cover the whole company and every provider, since AI started:** from the first
month of the AI period to the last month with operations data. They have no filters, so a
figure on the Summary always matches the same figure on the Use cases or Sales and renewals
page.

**Only the Spend page has filters:** months, teams (divisions) and providers. They keep
their choices when you leave the page and come back.

## Contracts

A model reads a contract, and a person approves it. Only an approved contract counts.

1. **Add contract:** choose its files (PDF with text, `.md` or `.txt`). They are saved in this
   install's `data\raw\contracts\<contract id>\` and its database. Nothing is sent to a model yet.
2. **Read the contract:** choose a model. Beside each one, the page says whether the contract is
   sent to the Claude API, which charges your account, or stays on your own server.
3. **Check it:** each fact is beside the contract, with its words highlighted. Correct what is wrong.
   An edit that breaks a rule is refused, with the reason.
4. **Approve** with your name. The prices are then written to `sunstone.contract_price`, each with
   the days it applies.

| To | Do this |
| --- | --- |
| Correct an approved contract | **Change**, then approve it again |
| Add an amendment | **Add an amendment**, have the contract read again, then approve it. If a service has two prices on one day, the page says which dates to enter |
| Go back to the approved contract | **Discard changes** |
| Delete a contract added by mistake | **Remove**. Only a contract that was never approved can be removed |

The approved contract stays in force until its changes are approved, and every approved version is
kept. If an amendment uses a new name for a service, the page asks whether it is one the contract
already prices.

**Set it up, for each install:**

- Run `sunstone db init`, then restart the dashboard. Until then, the page says the tables are missing.
- To read contracts, set `ANTHROPIC_API_KEY` in the install's `.env`, or add `[contract_reading]`
  to its `config.toml` for a model on your own server, as `config.example.toml` shows. Without
  either, contracts can be viewed but not read.

The dashboard has no logins: the name on an approval is what the person typed.

Contract prices are stored, but the dashboard does not compare them with your bills yet. That is
step 4 in [the contracts plan](contracts_page_plan.md).

## The rules, in short

The full rules are on the How we worked this out page, and in the docstrings of
`value_calculations.py` and `total_cost_of_ai.py`. In short:

1. **The total cost of AI** is everything AI costs, in six cost categories: AI seats, AI
   model usage and the cloud services that support AI (billed cost), and staff time on
   training, on looking after the AI tools, and on building and looking after the use cases
   (staff cost). **AI spend** is the first two: the billed cost of AI seats and AI model usage.
   Not counted: time spent working with AI (the hours saved already subtract it), one-time
   outside purchases (there are none), and seats nobody used, which belong to later work on
   usage and optimization. The plan behind this is
   [the total cost of AI plan](total_cost_of_ai_plan.md).
2. **Hours saved** compares the hours a piece of work takes with AI against its comparison
   group: the same kind of work, in the same months, done without AI. Redoing counts.
3. **Savings minus the total cost of AI** is staff time saved (hours saved, at the hourly
   cost of the person who did the work) plus other savings (payment errors caught, rework
   avoided), minus the use case's total cost of AI. Costs that no one use case causes
   (training, looking after the AI tools, cloud services for no one use case) are spread by
   each use case's share of AI spend. Every use case is judged by this same rule.
4. **How sure** comes from re-running the comparison 2,000 times on work drawn at random from
   what we have. Clear: at least 19 in 20 re-runs agree. Likely: at least 3 in 4. Otherwise it
   is too early to tell, and the verdict says so.
5. **Cash saved** is overtime and contractor spend below the team's average month before AI,
   plus planned hires that were not needed. It is what happened to spending, not proof that AI
   caused it.
6. **Sales and renewals** are reported by outcome, never added to the savings: the extra
   customers renewed with AI support, and the extra deals won with AI tools, each against the
   comparison group, with a year of their margin.

## Cost types

- **Billed cost** (`BilledCost`): what is paid, after credits. AI spend is always billed cost,
  and it is the figure to reconcile with a provider's console. So are the cloud services that
  support AI.
- **Usage before credits**: the effective cost (`EffectiveCost`) of `Usage` charges only. On
  free credits, billed cost can be zero while the usage is real; this is what the usage will
  cost once the credits run out. The Spend page offers it, and allocation coverage uses it.
- **Staff cost**: hours at each person's hourly cost (pay, benefits and overhead). It is what
  staff time saved, staff time on AI and the cost per piece of work are measured in.

The total cost of AI adds billed cost and staff cost, and every table of it names each cost
category's cost type. A cost category (what the money paid for) is not a cost type, nor FOCUS's
`ChargeCategory`.

## Where the data comes from

The company's operations (tasks, timesheets, the engineers' Jira issues for AI work, deals,
renewals, finance) and its cloud bill are simulated a week at a time by
`sunstone example advance`, which adds each week once it has ended (see
[the plan](weekly_synthetic_data_plan.md)); your real AWS and Google Cloud bills come from
`sunstone billing download`. All are loaded into the same tables and treated as one company.

Each charge's team comes from its own `division` tag first, then from the allocation rules
(see [Cost allocation](ALLOCATION.md)); a charge matching neither is **Untagged** and counts in
company totals but in no team's.

The **How we worked this out** page traces each table back through the provenance log: when
its file was loaded, the step that made the file (downloaded from a provider, transformed, or
generated with a seed), and the step before that. Run `sunstone provenance load` after loading
data to bring it up to date.

## Checks

- `tests/test_value_calculations.py`: each rule, on small examples you can check by hand.
- `tests/test_total_cost_of_ai.py`: the cost categories, staff time by month, and each use
  case's share, on one small company you can check by hand.
- `tests/test_answers.py`: the sentences, and that the figures add up (the use cases' AI spend
  to the bill, their total cost of AI to the whole total, the charts to the sentences).
- `tests/test_postgres_company_tables.py`: every figure is identical whether the company's
  tables come from its files or from PostgreSQL.
- `tests/test_postgres_contracts_page.py`: adding, reading, checking, approving and amending a
  contract on a disposable database, with a stand-in for the model.
- `tests/test_postgres_ai_value_explorer.py`: every page runs against a disposable database,
  shows only the filters it reads, and names its cost type, months and providers.
