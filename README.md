# Sunstone

Sunstone is a small, extensible reference implementation for **AI value realization**: connecting AI cost and usage to business tasks, quality, labor, outcomes, risk, financial realization, and portfolio decisions.

The first goal is not to build an enterprise platform. It is to make one evidence chain work end to end and then grow without rewriting the model.

## Features
### Sunstone MCP server
This folder lets an AI assistant, such as the Claude desktop app, answer questions from Sunstone’s FOCUS billing data.
#### Where MCP earns its place

Questions nobody planned for. A report answers what its designer expected. "Did the Bedrock rise come from the email workload, and what would it cost on a cheaper model?" needs a new report, or one conversation with an assistant that can query the data.
Several systems in one answer. With MCP servers for billing, tickets and chat, an assistant can tie a cost spike to the change ticket behind it and draft the message to its owner. A report stops at its own data.
A written answer or an action. Some people need "explain this to the CFO" or "open a ticket", not a chart.
Build once, use in many AI apps. MCP is a standard, so the same server works in Claude, in other AI assistants and in automated agents, without a separate integration for each.

## What is included

- PostgreSQL schema for use cases, workloads, AI usage, cost, tasks, evaluations, labor, outcomes, risk, controls, value claims, financial realization, and portfolio decisions.
- `ai_value_metric` registry for the complete measurement model, including metrics that do not yet have data.
- Typer CLI for database initialization, ingestion, validation, FOCUS conversion, and summary metrics.
- CSV ingestion for provider FOCUS 1.0–1.4 datasets, AI usage, and labor measurements, with file-level batch provenance. The legacy FOCUS-like starter cost format remains supported.
- Pure Python calculations for cost, cost per successful outcome, capacity released, capacity value, ROI, and risk-adjusted net value.
- Three internally consistent sample source files.
- Tests for calculations and validation.

Read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) first.

## Quick start

### 1. Create a PostgreSQL database

Example with Docker:

```bash
docker run --name sunstone-postgres \
  -e POSTGRES_USER=sunstone \
  -e POSTGRES_PASSWORD=sunstone \
  -e POSTGRES_DB=sunstone \
  -p 5432:5432 \
  -d postgres:17
```

### 2. Create and activate a Python environment

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
source .venv/bin/activate
```

Install Sunstone:

```bash
pip install -e ".[dev]"
```

Copy `.env.example` to `.env` and adjust `DATABASE_URL` if necessary. The repository is
Sunstone's first install; [Another company](#another-company-one-install-each) adds more.

### 3. Initialize the database

```bash
sunstone db init
```

The SQL files execute in filename order and are recorded in `sunstone.schema_migration`. Run `sunstone db init` again when upgrading an existing database; it applies only migrations that have not already been recorded.

### 4. Validate the sample files before loading

Load the sample files (steps 4 and 5, or `sunstone sample load`) only into a test
database, never into the one that holds your real AWS and Google Cloud bills. The sample
cost file has three made-up Amazon Bedrock charges, and once loaded they count in AI spend
alongside the real charges. Point `DATABASE_URL` at the test database while you load them.

```bash
sunstone validate data/sample/ai_usage.csv --domain usage
sunstone validate data/sample/focus_cost.csv --domain cost
sunstone validate data/sample/labor.csv --domain labor
```

### 5. Ingest them

```bash
sunstone ingest usage data/sample/ai_usage.csv
sunstone ingest cost data/sample/focus_cost.csv
sunstone ingest labor data/sample/labor.csv
```

The starter ingesters register placeholder use-case/workload dimension rows when a new ID appears. Those rows should be curated once a real use case is onboarded.

### 6. Produce a starter summary

```bash
sunstone metrics summarize
```

The summary deliberately distinguishes observed cost, usage, labor capacity, realized financial value, and modeled/claimed value.

### 7. Explain metrics and source batches

```bash
sunstone metrics explain UC-COMPLAINT-TRIAGE
```

The explanation shows contributing records, their evidence classes, and reconciliation with the summary views. For imported cost, usage, and labor it also shows the batch ID, original source filename, full SHA-256 hash, batch ingestion timestamp, input record count, and CSV transformation version.

Each successful file import creates one `sunstone.ingestion_batch` row. The hash covers the exact input bytes, including any UTF-8 BOM or line endings; validation and parsing use that same snapshot. The record count is the number of data rows processed in the whole file, including rows that update existing records, across all use cases. A valid headers-only file creates a zero-record batch. Failed imports roll back the batch and all associated writes.

Reimporting a file creates a new batch and updates each imported fact to reference that batch, without duplicating facts. Earlier batch metadata remains available, but historical fact versions and original file contents are not retained. Existing records have unknown batch provenance until reimported; financial realization and risk records retain their existing record-level provenance. Transformation versions identify Sunstone's per-domain CSV mapping, independently of the package version or FOCUS version, and should be incremented when that mapping changes.

The [retired complaint CRM example](docs/PROVENANCE_WALKTHROUGH.md) records a file-provenance test. Do not import that fixture: its paired task identifiers and invented timings do not provide a valid operational comparison.

## Command reference

Commands follow one pattern: `sunstone <data area> <action> <provider> [--options]`.
Each word is a level of the command tree, and `--help` works at every level:

```powershell
sunstone --help
sunstone billing --help
sunstone billing download --help
sunstone billing download aws --help
```

| Command | What it does | Example |
| --- | --- | --- |
| `db init` | Create the schema and apply any SQL migrations not yet applied | `sunstone db init` |
| `validate` | Check a Sunstone-format CSV file, or the rows already in PostgreSQL for a domain | `sunstone validate data/sample/labor.csv --domain labor` |
| `ingest usage` | Load a Sunstone-format AI usage CSV | `sunstone ingest usage data/sample/ai_usage.csv` |
| `ingest cost` | Load a Sunstone-format cost CSV (provider exports use `billing load`) | `sunstone ingest cost data/sample/focus_cost.csv` |
| `ingest labor` | Load a Sunstone-format labor CSV | `sunstone ingest labor data/sample/labor.csv` |
| `sample load` | Load all three sample files | `sunstone sample load` |
| `billing download aws` | Download one billing month of the AWS Data Exports FOCUS export from S3 and loads it into PostgreSQL | `sunstone billing download aws --billing-period 2026-11` |
| `billing download gcp` | Download one billing month of Google Cloud's FOCUS billing export from BigQuery and loads it into PostgreSQL | `sunstone billing download gcp --billing-period 2026-11` |
| `billing refresh` | Download and load this month, and last month until the 10th, from every provider in `[refresh]` in `config.toml`; with `--every-hours`, again and again, as an install's dekit runs it | `sunstone billing refresh --every-hours 6` |
| `billing download anthropic` / `openai` | Download one billing month of Anthropic's or OpenAI's cost and token usage from its admin API, convert the cost to FOCUS 1.2 rows, and load both (see [AI provider costs](#ai-provider-costs-anthropic-and-openai)) | `sunstone billing download anthropic --billing-period 2026-11` |
| `billing load` | Load one provider FOCUS file into PostgreSQL, replacing that month's earlier rows. For a downloaded file the name is enough; files from elsewhere need `--focus-version`, `--source-system` and `--snapshot-key` | `sunstone billing load <csv>` |
| `billing check` | Check that each loaded billing month is current, complete and invoiced; prints BilledCost to compare with the provider's console | `sunstone billing check` |
| `billing sync gcp` | Audit and download Google Cloud billing in one step; `--ingest` also loads it | `sunstone billing sync gcp --billing-period 2026-11 --ingest` |
| `usage download aws` | Download one billing month of Amazon Bedrock usage (calls and tokens per model) from CloudWatch, available within minutes, and loads it | `sunstone usage download aws` |
| `usage sync gcp` | Google Cloud cost-and-usage for one month; `--telemetry` adds application and Cloud Monitoring evidence | `sunstone usage sync gcp --billing-period 2026-11 --telemetry` |
| `pricing sync gcp` | Retrieve dated public Google Cloud prices for one month | `sunstone pricing sync gcp --billing-period 2026-11` |
| `metrics summarize` | Operational and financial summary from PostgreSQL | `sunstone metrics summarize` |
| `metrics explain` | Explain a use case's metric calculations and record-level provenance | `sunstone metrics explain UC-COMPLAINT-TRIAGE` |
| `focus validate` | Check a FOCUS file against Sunstone's versioned ingestion schema | `sunstone focus validate <csv> --focus-version 1.2` |
| `focus tools` | Show whether the official focus-converter is installed | `sunstone focus tools` |
| `focus convert` | Convert a provider's native export to FOCUS with the official focus-converter | `sunstone focus convert aws <input folder> <output folder>` |
| `finding ask` | Answer one question with the Claude API, accepting only an answer that obeys the finding ontology (see [Findings](docs/FINDINGS.md)) | `sunstone finding ask docs/examples/finding_request_cheaper_model.toml` |
| `contract extract` | Extract a vendor contract's contract period, billing terms and price per service with the Claude API, accepting only facts that obey the contract ontology and quote the contract exactly (see [Contract extraction](docs/CONTRACT_EXTRACTION.md)) | `sunstone contract extract order_form.pdf --output data/contracts/vendor.json` |
| `contract evaluate` | Measure how accurately a model extracts the reviewed contract cases, with its tokens, calculated cost and refusals, and store the results in PostgreSQL. Names and units are scored by meaning: a judge model on your own Ollama server decides the ones worded unlike the reviewed answer (see [Measuring accuracy](docs/CONTRACT_EXTRACTION.md#measuring-accuracy)) | `sunstone contract evaluate evals/contract_extraction --model qwen --dry-run` |
| `contract eval-load` | Store saved evaluation runs in PostgreSQL, and score every stored answer again with today's reviewed answers and rulings. The model measured is not called | `sunstone contract eval-load evals/contract_extraction` |
| `contract eval-report` | Show how accurately each model reads contracts: the latest runs side by side, and one line per run | `sunstone contract eval-report` |
| `mcp serve` | Let an AI assistant such as the Claude desktop app read Sunstone's data and metrics over MCP; the app starts it (see [the MCP server guide](docs/MCP_SERVER.md)) | `sunstone mcp serve` |

The `billing download aws` and `gcp` commands share their options and behaviour; only the
source (and its own settings) differ:

| Option | Meaning |
| --- | --- |
| `--billing-period YYYY-MM` | The one month to download. Left out, it is the current month (UTC) |
| `--dry-run` | Only check what would be downloaded; save nothing |
| `--force` | Save the month again even if it is unchanged since the last download |
| `--no-load` | Only save the files, to inspect them first. By default the month is also loaded into PostgreSQL; an unchanged month loads its most recent file again |
| `--config` | The settings file (`config.toml`) with the `[aws]` or `[gcp]` section |

Exit codes: 0 success or unchanged, 1 error, 2 nothing to download yet.

## Download provider billing data

Sunstone downloads one billing month at a time from each provider's FOCUS
billing export, keeps the files exactly as they arrived under
`data/raw/<provider>/`, and loads them into PostgreSQL.

1. Copy `config.example.toml` to `config.toml` and fill in the `[aws]` and
   `[gcp]` sections. `config.toml` is listed in `.gitignore`.
2. Install the provider support you need: `pip install -e ".[aws]"` and/or
   `pip install -e ".[gcp]"`.
3. Download and load:

```powershell
sunstone billing download aws --billing-period 2026-11   # AWS Data Exports (FOCUS 1.2, Parquet) from S3
sunstone billing download gcp --billing-period 2026-11   # Google Cloud FOCUS export from BigQuery
```

With `--no-load`, each command only saves the files and prints a short
`sunstone billing load <file>` command, so you can inspect the files first.
If the download succeeds but loading fails (for example, PostgreSQL is not
running), the files stay saved and the command says how to load them later.

### AI provider costs: Anthropic and OpenAI

Neither provider has a FOCUS export, so `sunstone billing download anthropic` and
`sunstone billing download openai` read each one's admin API instead: cost by day, and
token and request counts by day and model. The answers are saved under
`data/raw/<provider>/<month>/`; the costs are converted into FOCUS 1.2 rows beside them
(marked as converted by Sunstone in their metadata file) and loaded like any bill, and
the token counts go into `sunstone.provider_usage_metric`.

1. Put `ANTHROPIC_ADMIN_KEY` and `OPENAI_ADMIN_KEY` in the install's `.env`. An
   Anthropic Admin key needs a Claude Console organization.
2. For OpenAI, add the `[openai]` section with your `organization_id` to `config.toml`
   (see `config.example.toml`).
3. Download one month at a time, such as `--billing-period 2026-11`. The current month
   runs to the start of today. Downloading a month again replaces its earlier load.

The cost is the API's cost after discounts and before credits (BilledCost, EffectiveCost
and ContractedCost); its list-price cost is ListCost. Credits and prepaid balances are not
in these APIs, so the figures may not match an invoice. Claude Pro and Max subscriptions
are not included.

All the download commands log plain-sentence progress to the console and to
`logs/sunstone.log`, and record provenance events (what was retrieved, from
where, to where, how many rows) in `data/provenance/events.jsonl`. See
[Provider billing ingestion](docs/PROVIDER_BILLING.md) for setup, permissions,
file layout, and refresh rules, and the [glossary](docs/glossary.md) for the
FinOps terms used.

## Real AWS workload

The [AWS customer email workload](docs/AWS_WORKLOAD.md) sends synthetic customer emails
through API Gateway, Lambda, Amazon Bedrock (Claude 3 Haiku) and SNS in your own AWS
account, creating real AI usage. `src/workloads/aws/aws_email_workload.py --count N`
shows a plan and its estimated cost; add `--execute` to send. It sends at most 500
emails per run and refuses runs over the monthly budget in `config.toml`.

## Real GCP workload

The [GCP document-triage workload](docs/GCP_WORKLOAD.md) makes real Vertex AI requests and exercises the existing Cloud Storage, Pub/Sub, and BigQuery resources. It records measured usage and provider response metadata, with a separate path to Google's billing export. Running it without `--execute` only shows a local plan.

## The dashboard: AI spend, and what we get for it

The dashboard answers five plain questions about the company's AI: how much we spend on it,
what it is doing for us, whether it pays for itself, whether it has saved real money yet, and
whether it is helping sales and keeping customers. Start it with
`scripts\run_ai_value_explorer.bat` (http://127.0.0.1:8504). It reads only PostgreSQL, so
load the data first, in this order:

```powershell
sunstone db init
sunstone example advance          # the example company, up to the last complete week
sunstone billing download aws
sunstone billing download gcp
sunstone allocation load-rules
sunstone provenance load
```

The example company gains a week of data every week: `scripts\advance_example_company.bat`
runs `sunstone example advance`, and a Windows scheduled task can run it every Monday morning
(see [the weekly simulation plan](docs/weekly_synthetic_data_plan.md)).

It has six pages: **Summary** (the five answers, one sentence and one chart each),
**Spend**, **Use cases**, **Sales and renewals**, **Contracts** (what your vendors' contracts say
you pay, read by a model and approved by you), and **How we worked this out** (the rules in
plain words, data status, allocation coverage, and where each table's data came from). Only
Spend has filters; the other pages cover the whole company since AI started. Every chart says
which cost type, months and providers it covers. See [the dashboard guide](docs/DASHBOARD.md).

Charges reach a division by their own tags first, then by the rules in
`src/sunstone/config/allocation_rules.toml`, and are otherwise shown as Untagged; see
[Cost allocation](docs/ALLOCATION.md) and the [tagging guide](docs/TAGGING_GUIDE.md).

Retrieve dated public GCP prices with `sunstone pricing sync gcp --billing-period 2026-11`.
Prices are versioned separately; estimates never enter reported financial totals. See
[Pricing and estimates](docs/PRICING.md).

## AI assistants: the MCP server

`sunstone mcp serve` lets an AI assistant, such as the Claude desktop app, answer questions
from Sunstone's data over MCP (Model Context Protocol). Its tools call the same `metrics.py`
definitions as the dashboard, and it can only read: SQL the model writes runs as a separate
role that may only read. Install it with `pip install -e ".[mcp]"` and see
[the MCP server guide](docs/MCP_SERVER.md) for the setup.

### Over HTTP: AI spend and value answers (`sunstone mcp serve-http`)

A second MCP server answers Sunstone's three questions (how much are we paying for AI, what
do we get for it, could we spend less) in plain terms. It has ten read-only tools, from
`get_started` (the four paths: investigate spend, value creation, value capture, decide) to
`compare_value_created_to_captured`, four reference documents (the metric catalog, the
glossary and the data dictionary) and four prompts. Three of them return an answer Sunstone
writes itself, for Claude to show as written, so the figures never depend on Claude choosing
a tool: `ai_spend_last_month` (optional month), `value_created_vs_captured` (optional team),
and `ask_sunstone`, which matches a question in your own words to those answers by fixed
phrases (src/sunstone/services/question_matching.py) and lists the questions it answers
when nothing matches. The fourth, `explain_my_ai_bill`, has Claude call the tools. Every answer
comes in the same envelope: a result ID that `trace_result` follows back to its queries and files, the
period, when the data was loaded, the cost basis, the evidence grade, assumptions, caveats,
and two or three suggested next questions. It also carries a `source` line, such as
`Source: Sunstone summarize_spend, result …; November 2026; cost basis EffectiveCost; data as of
2026-12-07 01:39 UTC; request cd66b3c6.` The request ID at the end names the call in the server's
log (see below); it differs on every call, while the result ID stays the same for the same
question and data. The server's instructions tell Claude to copy it after every figure it
gives, and to label anything else as its own reasoning.

The server is a thin FastMCP layer (`src/sunstone/adapters/mcp_http_server.py`) over the
services in `src/sunstone/services/`. These use the dashboard's own calculations in
`src/sunstone/metric_core/`, so both give the same figures. The value tools read the example
company, which is synthetic.

Run it locally. It serves `http://127.0.0.1:8000/mcp` (change it with `--host` and `--port`)
and reads PostgreSQL from `DATABASE_URL`, with every session read-only:

```powershell
pip install -e ".[mcp]"
sunstone mcp serve-http
```

While developing, `sunstone mcp serve-http --reload` restarts the server whenever a `.py` or
`.toml` file in `src/sunstone` changes, a few seconds after you save. Each restart sets up the
log and tracing again. On Windows it needs a console for its output, such as a terminal or a
dekit task: with the output redirected to a file, the server notices a change but cannot
restart. After a restart, Claude Code may need to reconnect to the server (`/mcp`).

Read its log. The server writes to its own file, `logs/sunstone_mcp_http.log`. Every tool
call, prompt and resource read gets a start line ("Tool summarize_spend started: ..."), an end
line ("finished in 0.89 seconds", or "failed after ..." with the error), and a request ID
such as `[req=cd66b3c6]` on every line it causes, including the data reads.
`sunstone mcp calls` reads it back. With nothing after it, it lists the recent calls (when,
request ID, tool, outcome, time, inputs). Given a request ID from that list or from the end
of a source line in Claude, or a result ID
(whole or in part) copied from a Sunstone source line in Claude, it shows that call's lines:

```powershell
sunstone mcp calls
sunstone mcp calls cd66b3c6
sunstone mcp calls b1b82ee26c1d
```

For Seq, set `format = "json"` under `[logging]` in `src/sunstone/config/mcp_server.toml` and
restart the server. It then writes `logs/sunstone_mcp_http.clef` instead: one JSON event per
line in Seq's Compact Log Event Format (CLEF), with the request ID as a `RequestId` property
that Seq can filter on. The console stays text, and `sunstone mcp calls` reads the `.clef`
file. Load it into a running Seq with seqcli, which comes with Seq:

```powershell
& "C:\Program Files\Seq\Client\seqcli.exe" ingest -i logs\sunstone_mcp_http.clef --json -s http://localhost:5341
```

Trace it. With OpenTelemetry tracing on, each MCP request is one trace in a viewer such as
Jaeger: FastMCP's span for the request (`tools/call summarize_spend`, with
`sunstone.request_id`), Sunstone's `service summarize_spend` step under it (inputs, result ID,
rows and bytes returned, and an event for each source read), and a timed `read <source>` step
for each PostgreSQL query (its SQL, with placeholders only, and rows and bytes). Install the
tracing packages, start Jaeger (`jaeger.exe` from the jaegertracing GitHub releases), set
`endpoint = "http://localhost:4318"` under `[tracing]` in `src/sunstone/config/mcp_server.toml`,
and restart the server; the traces are at `http://localhost:16686`, under the service
`sunstone-mcp`. In the JSON log, each event inside a request also carries its trace and span
(`@tr`, `@sp`). An empty endpoint, the default, turns tracing off.

```powershell
pip install -e ".[tracing]"
```

See which question each call was for. Every tool takes an optional `question`: the user's
question, word for word, which the server instructions ask the model to pass on every call
made to answer it. It never changes the answer or its result ID. The line after each start
line says where the call came from: "Asked in session ... by claude-code ..., for question
1a2b3c4d: What did we spend ...". The question ID comes from the question's words alone. In
the JSON log every line of the call carries `QuestionId` and `SessionId`; in a trace, the
request's span carries `sunstone.question_id`, `sunstone.question` and `sunstone.client`
(FastMCP adds `mcp.session.id`), so Jaeger's Attributes search `sunstone.question_id=1a2b3c4d`
finds all of a question's calls. The model may still leave `question` out; those calls show
as "no question given".

Watch it. The MCP activity viewer reads the server's log and lists the questions, newest
first, each with its calls in order: a timeline (for two calls or more), then each call's
inputs, outcome, result IDs, the tables it read, its log lines and a link to its trace in
Jaeger (`viewer_url` under `[tracing]`, `http://localhost:16686` by default). Calls
with the same question ID are one question while each starts within five minutes of the one
before; calls with no question are grouped the same way per Claude window. Each question in
the list shows its question ID. Each call that succeeded also shows what it returned, exactly
as the client received it: the answer's rows as tables, then the whole answer as JSON. The
server keeps those in `logs/sunstone_mcp_http.results.jsonl`, one JSON line per call, rotated
like the log; the log itself never holds them. That file holds the answers, billing figures
included, and `logs/` stays out of git; `keep_results = false` under `[logging]` turns it
off. The viewer refreshes every 5 seconds and needs no database:

```powershell
.venv\Scripts\python.exe -m streamlit run src/workloads/mcp_activity/mcp_activity.py --server.address=127.0.0.1 --server.port=8506
```

Test it. The first command runs the server's own tests, through FastMCP's in-memory client;
the second runs everything:

```powershell
pytest tests/test_mcp_http_server.py tests/test_mcp_call_log.py tests/test_mcp_call_history.py tests/test_clef_logging.py tests/test_mcp_tracing.py tests/test_serve_http_reload.py tests/test_mcp_question_context.py tests/test_mcp_questions_asked.py tests/test_mcp_call_results.py tests/test_mcp_activity_viewer.py tests/test_services_spend.py tests/test_services_value.py tests/test_services_data_trust.py
pytest
```

Connect Claude to it:

- **Claude Code**, on the same computer, can reach localhost:
  `claude mcp add --transport http sunstone http://localhost:8000/mcp`
- **claude.ai or the Claude desktop app, as a custom connector.** Claude connects from
  Anthropic's cloud, not from your computer, so localhost won't work. It needs a public
  HTTPS address on port 443. Deploy the `Dockerfile` (for example to Google Cloud Run), then
  go to claude.ai/customize/connectors, choose **Add**, then **Add custom connector**, and
  enter `https://<your-service>/mcp`. The server has no sign-in of its own yet, so anyone
  with the address can read what it serves. Point a public deployment at a database that
  holds the synthetic example company only, never your real bills.

`docs/mcp_test_questions.md` lists 30 questions a CFO or team lead might ask, each with the
tool it should lead to, for checking the model's tool choices by hand.

## Another company: one install each

Each company gets its own **install**: a folder, a database and three ports of its own, all
running this repository's code. `SUNSTONE_INSTALL_DIR` names the folder; when it is not set,
the install is the repository itself, as before. There is no tenant chooser: the install you
start decides the company. [docs/separate_installs_plan.md](docs/separate_installs_plan.md)
explains the design.

An install folder holds `.env` (database and the company's name), `config.toml` and
`gcp_config.json` (its cloud accounts, if any), `allocation_rules.toml`, `everyday_names.toml`,
`mcp_server.toml`, `dekit.yaml`, a launcher, and its own `data\` and `logs\`. A file missing
from the folder stops the command that needs it: an install never borrows another's settings.

The synthetic example company runs as its own install, **Kestrel Analytics**, in
`C:\SunstoneTenants\kestrel` (MCP server 8100, dashboard 8604, activity viewer 8606): use it
for demos. The repository's own `dekit.yaml` runs only Jaeger, the trace viewer every install
shares; each install's `dekit.yaml` runs its programs.

To add one, such as Kestrel Analytics:

1. Copy `install_template\` to the new folder, such as `C:\SunstoneTenants\kestrel`. Rename
   `.env.example` to `.env` and `sunstone-INSTALL.bat` to `sunstone-kestrel.bat`, then replace
   the `<...>` placeholders, and choose three free ports.
2. Create its login and database. The script asks for the new login's password and writes
   the connection to the folder's `.env`:

   ```powershell
   .venv\Scripts\python.exe scripts\create_install_database.py C:\SunstoneTenants\kestrel sunstone_kestrel
   ```

3. In the install folder: `.\sunstone-kestrel.bat db init`, then load its data (for the example
   company, copy `data\raw\synthetic\company.json` and run `.\sunstone-kestrel.bat example
   advance`; for real bills attributed to the example company's teams, run `.\sunstone-kestrel.bat
   example load-teams` and `allocation load-rules` before loading the bills).
4. `dekit up` in the install folder, then connect Claude Code:
   `claude mcp add --transport http sunstone-kestrel http://localhost:8100/mcp`
5. For real bills, list the providers under `[refresh]` in the install's `config.toml`, set
   the `refresh` task's `autostart: true` in its `dekit.yaml`, and run `dekit reload --yes`:
   dekit then downloads and loads the bills every 6 hours. An Anthropic or OpenAI month
   that has not changed is not saved again.

After a code update, run `db init` in every install: the dashboard and the MCP server warn at
start-up about SQL files a database has not applied.

## FOCUS conversion

For complete provider billing imports, schema validation, Google FOCUS exports,
and refresh semantics, see [Provider billing ingestion](docs/PROVIDER_BILLING.md).
Migration `005_focus_billing.sql` preserves full billing details in `fact_cost`
and adds the FOCUS supporting datasets. Unassigned charges remain under
`UC-UNALLOCATED` until explicit attribution/allocation is available.

Use separate commands for provider cost-and-usage and billing:

```powershell
sunstone usage sync gcp --billing-period 2026-11
sunstone usage sync gcp --billing-period 2026-11 --telemetry
sunstone billing sync gcp --billing-period 2026-11
```

The usage command retrieves provider quantities and costs by default.
`--telemetry` explicitly adds application evidence and Cloud Monitoring model
metrics. The billing command retrieves provider billing data only. Add
`--ingest` to import downloaded provider costs; application telemetry is imported
only when `--telemetry` is present on the usage command. Both commands use the
same cost snapshot identity, so running both does not duplicate charges.

Run `sunstone db init` to apply all pending database migrations; `--ingest`
also applies them automatically. PostgreSQL imports use buffered `COPY` staging
and set-based upserts for usage, cost, labor, and all supported FOCUS datasets.

The FinOps Foundation maintains the open-source FOCUS Converter. Sunstone does not reimplement it. Install the optional dependency:

```bash
pip install -e ".[focus]"
```

Then use Sunstone as a thin orchestration wrapper:

```bash
sunstone focus tools
sunstone focus convert aws /path/to/aws/cur /tmp/focus-output --data-format parquet --parquet-data-format dataset
```

The wrapper calls the official `focus-converter` executable. The official converter currently supports AWS, Azure, GCP, and OCI. For conformance testing, use the FinOps Foundation's separate FOCUS Validator as a CI/data-quality step rather than duplicating its rules in Sunstone.

## Repository layout

```text
Sunstone/
├── README.md
├── pyproject.toml
├── .env.example             # template for .env (DATABASE_URL)
├── install_template/        # the files of a new install folder, one per company
├── config.example.toml      # template for config.toml (provider billing exports)
├── docs/                    # ARCHITECTURE.md, PROVIDER_BILLING.md, glossary.md and more
├── sql/                     # migrations, applied in order by `sunstone db init`
│   ├── 001_schema.sql
│   ├── 002_core_tables.sql
│   ├── 003_views.sql
│   ├── 004_ingestion_batch.sql
│   ├── 005_focus_billing.sql
│   └── 006_price_catalog.sql
├── src/sunstone/
│   ├── cli.py               # the `sunstone` command
│   ├── config.py            # settings from .env and config.toml
│   ├── logging_setup.py     # console, logs/sunstone.log, logs/sunstone_mcp_http.log
│   ├── provenance.py        # provenance events in data/provenance/events.jsonl
│   ├── db.py                # PostgreSQL connection and migrations
│   ├── bulk.py              # bulk COPY and upsert shared by the importers
│   ├── ingestion.py         # usage, legacy cost and labor CSV importers
│   ├── provider_billing.py  # provider FOCUS snapshot importer
│   ├── focus_dataset.py     # versioned FOCUS schemas, checks and CSV text rules
│   ├── focus.py             # wrapper for the official FOCUS Converter
│   ├── validation.py        # CSV and database checks
│   ├── metrics.py           # metric calculations
│   ├── mcp_server.py        # `mcp serve`: Sunstone's data and metrics for AI assistants
│   ├── read_only_query.py   # the guards on SQL an AI model writes
│   ├── finding_ontology.py  # what an AI-written answer must contain, and its rules
│   ├── finding_client.py    # `finding ask`: a question answered and checked
│   ├── contract_ontology.py # the facts a contract extraction holds, and their rules
│   ├── contract_extraction.py # `contract extract`: a contract's facts, read and checked
│   ├── contract_evaluation/ # reviewed cases for contract extraction, their scorer, the judge of wordings, and evaluation runs with their report
│   ├── structured_answers.py  # a model's answers, shaped and checked by an ontology
│   ├── ollama_client.py     # asks a model on an Ollama server, such as Qwen
│   ├── cost_allocation.py   # allocation rules: which division each charge belongs to
│   ├── example_company.py   # loads the example company's tables into PostgreSQL
│   ├── company_simulation/  # the example company, simulated a week at a time
│   ├── company_tables.py    # the company's tables, as the value calculations read them
│   ├── metric_core/         # the value and spend rules, shared by the dashboard and MCP
│   ├── data_access/         # read-only data for `mcp serve-http`
│   ├── services/            # `mcp serve-http`'s answers, each with a result ID
│   ├── adapters/            # `mcp serve-http`: the FastMCP server over the services
│   ├── pricing.py           # dated public price catalogs
│   ├── estimates.py         # on-demand estimates from those prices
│   ├── gcp_telemetry.py     # Cloud Monitoring metrics
│   ├── billing/
│   │   ├── aws_focus.py     # `billing download aws`
│   │   ├── gcp_focus.py     # `billing download gcp`
│   │   ├── anthropic_costs.py # `billing download anthropic`
│   │   ├── openai_costs.py  # `billing download openai`
│   │   ├── vendor_api.py    # what those two share
│   │   └── gcp_audit.py     # `usage sync gcp` and `billing sync gcp`
│   ├── config/              # GCP project, allocation rules and token meter settings
│   └── schemas/             # bundled FOCUS column catalog
├── src/workloads/           # the real AWS and GCP workloads, and the AI spend dashboard
│   ├── metrics_dashboard/   # the explorer, its spend panels and the generator
│   ├── contract_review/     # a contract's facts beside its text, for the pages that edit them
│   └── reviewed_answer_editor/ # reads and edits the reviewed contract answers in evals/
├── evals/                   # contract packets with reviewed answers, to measure extraction
├── scripts/                 # helper scripts (dashboard, workload, data refresh)
├── provision/               # Terraform for the lab cloud environments
├── data/sample/             # small sample files for local development
├── tests/                   # pytest; PostgreSQL tests need SUNSTONE_TEST_DATABASE_URL
│   └── data/example_company/  # one generation of the company, for the tests
│
│   Created when you run Sunstone, and listed in .gitignore:
├── config.toml, .env
├── data/raw/                # provider files exactly as downloaded, and the generated
│                            #   company in data/raw/synthetic/<generation time>/
├── data/prepared/           # files derived from them for loading
├── data/provenance/         # events.jsonl
├── data/local/              # audits, workload runs and price evidence
└── logs/                    # sunstone.log; sunstone_mcp_http.log (the HTTP MCP server)
```

## Design rules

1. **PostgreSQL is the system of record.** Excel/CSV/JSON/Parquet are sources or exports, not the authoritative calculation layer.
2. **Value claims carry provenance.** A modeled value is never silently promoted to realized financial value.
3. **Common attribution keys matter more than fancy tooling.** `use_case_id`, `workload_id`, `task_id`, and `experiment_id` are preserved across sources.
4. **External standards stay external.** FOCUS and OpenTelemetry are integration boundaries; Sunstone should not fork their semantics.
5. **One vertical slice first.** Add sources and automation only after one use case can be traced from cost to decision.

## Tests

```bash
pytest
```

Unit tests do not require a live PostgreSQL instance. To also run the PostgreSQL migration, ingestion, and CLI integration tests, set `SUNSTONE_TEST_DATABASE_URL` to a test server connection before running `pytest`. That role must have `CREATE DATABASE` privilege. Each integration test creates and drops its own temporary database; it does not modify the database named in the connection URL.

```powershell
$env:SUNSTONE_TEST_DATABASE_URL = "postgresql://sunstone:sunstone@localhost:5432/postgres"
pytest
```

## Code style

[Ruff](https://docs.astral.sh/ruff/) formats and lints the code; its settings
are in `pyproject.toml` (99-character lines, PEP 8 naming, no blind
`except Exception` without a stated reason). It is installed with `.[dev]`.
Before committing:

```bash
ruff format .
ruff check .
```

Both commands cover every Python file in the folder, including files not yet
committed; name specific files to limit them. GitHub Actions
(`.github/workflows/checks.yml`) runs both checks and the full test suite,
including the PostgreSQL tests against a temporary PostgreSQL server, on every
push and pull request. `git config blame.ignoreRevsFile .git-blame-ignore-revs`
makes `git blame` skip the formatting-only commit.
