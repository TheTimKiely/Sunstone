# The AI value explorer

Sunstone's dashboard answers one question for the company: **is AI worth it, and can we
trust the numbers?** It reads only PostgreSQL; nothing on a page is read from a file.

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

The code is in `src/workloads/metrics_dashboard/`: `ai_value_dashboard.py` sets up the pages
and the sidebar, `app_pages/` holds one file per page, and `dashboard_data.py` reads the data
and applies the filters.

## The filters

The sidebar's filters apply to every page:

| Filter | What it does |
| --- | --- |
| Months | Limits spend and AI usage to the chosen billing months. Defaults to the latest six months with operations data (tasks); later months hold billing data only |
| Divisions | Limits which divisions, and their projects, the charts show |
| Use cases | Limits the unit economics table and trend on the Value page |
| Providers | Limits the bill to the chosen FOCUS `ProviderName`s |

**Value is measured over the whole AI period**, whatever months are chosen. Each use case is
compared with its whole baseline (the months before AI) or with the no-AI group in the same
months, and AI spend is taken over the same AI period, so net value and return per AI dollar
never set one period's value against another period's spend. The months filter changes the
spend views only.

## The pages

| Page | The question it answers | What it shows |
| --- | --- | --- |
| **Overview** | Is AI worth it? | AI spend, hands-on hours saved, value captured, net value and value per AI dollar; how current the data is and how much spend is allocated to a division; AI spend by month; the four main charts by division or project |
| **Spend** | What do we spend on AI, where, and is it growing? | Spend by division or project; AI and other cloud spend by month and provider; spend by service. Cost basis: billed cost, or usage before credits |
| **Impact** | What is AI changing in the work? | Hands-on time, rework, elapsed time and task volume, against the no-AI group or the baseline |
| **Value** | What is that worth, and does it beat the cost? | Value captured and net value; unit economics per use case, with its monthly cost per unit; outcome values (renewals, deals won) with their ranges |
| **Evidence** | Can we trust these numbers? | For a billing month: data status, cost by provider and charge category, usage before credits by service, Bedrock calls and tokens from CloudWatch. For the months: allocation coverage. For each table: where its data came from |

Every chart and table states its cost type, its months and its providers. Every page has
an expander with the SQL that read its data, which you can run yourself.

## Cost types

- **Billed cost** (`BilledCost`): what is paid, after credits. The figure to reconcile with
  a provider's console.
- **Usage before credits**: the effective cost (`EffectiveCost`) of `Usage` charges only. On
  free credits, billed cost can be zero while the usage is real; this is what the usage will
  cost once the credits run out.
- **Labor at loaded hourly rates plus AI cost**: the cost per unit of work in the unit
  economics, so work with and without AI can be compared.

## Where the data comes from

The company's operations (tasks, timesheets, deals, renewals, finance) and its cloud bill
are simulated a week at a time by `sunstone example advance`, which adds each week once it
has ended (see [the plan](weekly_synthetic_data_plan.md)); your real AWS and Google Cloud
bills come from
`sunstone billing download`. All are loaded into the same tables and treated as one company.

Each charge's division comes from its own `division` tag first, then from the allocation
rules (see [Cost allocation](ALLOCATION.md)); a charge matching neither is **Untagged** and
counts in company totals but in no division's.

The **Evidence** page traces each table back through the provenance log: when its file was
loaded, the step that made the file (downloaded from a provider, transformed, or generated
with a seed), and the step before that. Run `sunstone provenance load` after loading data to
bring it up to date.

## Checks

- `tests/test_postgres_company_tables.py`: every figure is identical whether the company's
  tables come from its files or from PostgreSQL.
- `tests/test_postgres_ai_value_explorer.py`: every page runs against a disposable database
  and names its cost type, months and providers.
