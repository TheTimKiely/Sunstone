# Sunstone: project instructions

My general coding standards (naming, Don't Repeat Yourself, error handling,
logging) apply here too. This file adds what is specific to Sunstone.

## What this project is

Sunstone is a hands-on learning project. I am using it to learn FinOps (the
practice of managing and optimizing cloud spending) with my own AWS and Google
Cloud accounts. The focus area is **FinOps for AI**: understanding what AI and
machine-learning workloads cost.

The pipeline:

1. **Ingest**: download usage and billing data from AWS and Google Cloud,
   preferably in the FOCUS format.
2. **Land**: save the downloaded files unchanged under `data/raw/<provider>/`.
3. **Load**: load the raw files into PostgreSQL for SQL analysis.
4. **Analyze**: calculate cost metrics.
5. **Present**: show results in a Streamlit dashboard (`dashboard.py`).

Because this is a learning project, **the code is also my teaching material.**
I should be able to read it, and read the logs, and understand what FinOps
data looks like and how each number is produced.

## Domain language: use FOCUS terms

FOCUS (FinOps Open Cost and Usage Specification) is the open standard for
cloud billing data. It is the domain language for this project.

- Use FOCUS column names exactly as the specification spells them (for
  example `BilledCost`, `EffectiveCost`, `ListCost`, `ContractedCost`,
  `ChargeCategory`, `ChargePeriodStart`, `BillingPeriodStart`, `ServiceName`,
  `ServiceCategory`, `SubAccountId`, `ResourceId`, `ConsumedQuantity`,
  `ConsumedUnit`, `PricingUnit`, `BillingCurrency`, `Tags`).
- Python variables and functions that refer to those concepts use the same
  words in snake case: `effective_cost`, `charge_period_start`.
- Record which FOCUS version each file follows. AWS and Google Cloud may
  export different versions, and column names can change between versions.
- Where a provider's native export uses its own names instead of FOCUS names,
  map them to FOCUS in one clearly named mapping (one per provider), with a
  comment for each mapping.
- **Always say which cost type a number is.** Never label anything just
  "cost". Billed cost (what appears on the invoice), effective cost (cost
  after discounts and spreading up-front commitments over time), list cost
  (public on-demand price), and contracted cost (price after negotiated
  discounts) answer different questions. Every metric name, chart title, and
  column header must state which one it uses.
- The first time a FinOps concept appears in a module, add a short comment or
  docstring explaining it in plain English.
- Keep a glossary in `docs/glossary.md`. When you introduce a new FinOps term
  in code, add or update its entry.

## Data provenance (required)

I need to be able to answer, for any number on the dashboard: where did this
data come from, when was it retrieved, and what was done to it?

### Provenance event log

Every data retrieval and every load or transformation step writes one event
to an append-only log at `data/provenance/events.jsonl` (one JSON object per
line). The same events are loaded into a PostgreSQL table named
`provenance_events` so the dashboard can show them.

Each event records:

| Field | Meaning |
|---|---|
| `event_id` | Unique ID for this event |
| `run_id` | ID shared by all events in one program run, so a run can be traced end to end |
| `event_time_utc` | When the event happened, in UTC, ISO 8601 format |
| `event_type` | What happened: `api_request`, `file_download`, `file_load`, `transformation`, `calculation` |
| `provider` | `aws` or `gcp` |
| `source` | Where the data came from: API endpoint and operation, S3 bucket and key, BigQuery table, or input file path |
| `request_parameters` | The parameters used (billing period, filters), with no secrets |
| `destination` | Where the data went: file path or PostgreSQL table name |
| `row_count` | Number of rows produced, where applicable |
| `size_bytes` | File size in bytes, where applicable |
| `sha256` | Checksum of downloaded or written files, so I can tell whether a file changed |
| `focus_version` | FOCUS version of the data, if known |
| `billing_period` | The billing month the data covers |
| `duration_seconds` | How long the step took |
| `status` | `success` or `failure` |
| `error_message` | The error, if the step failed |
| `inputs` | For transformations and calculations: the provenance event IDs or tables used as input (this is the data lineage) |

All provenance code lives in one module (`provenance.py`). Other code calls it
rather than writing log records itself.

### Downloads and raw files

- Raw files in `data/raw/` are never modified after download. Any cleaning or
  reshaping produces new tables or files; the original stays as it arrived.
- File names include the provider, the billing period, and the download
  timestamp, so I can tell them apart without opening them.
- Re-downloading the same billing period must not create duplicate rows when
  loaded. Loading is repeatable (running it twice gives the same result).
- Billing data for the current month keeps changing until the month closes,
  and charges can be restated after that. Record the download time with every
  file and show the "data as of" time on the dashboard.

## Transformations and calculations

- For every transformation, log and record: the row count before and after,
  and the total cost before and after (stating the cost type). If rows are
  dropped or filtered, log how many and why. Never drop rows silently.
- Count and log rows with missing values in key columns (cost, dates, service,
  account) rather than quietly ignoring them.
- **Reconciliation:** after loading, the total billed cost per billing period
  should match what the provider's console shows for that month. Provide a
  check that reports the totals so I can compare them, and log any mismatch
  as a warning.
- Each metric is defined once, in `metrics.py` (or a SQL file it uses), with a
  docstring giving the formula in plain English, which cost type it uses, and
  why the metric matters in FinOps. The dashboard and any reports use those
  definitions; they do not recalculate metrics themselves.
- SQL is formatted for reading, one clause per line, with comments explaining
  any non-obvious step.

## Money, dates, and units

- Store and calculate cost with `DECIMAL` in PostgreSQL and `Decimal` in Python,
  not floating point, so totals do not drift.
- Always keep the currency alongside amounts. Never add amounts in different
  currencies.
- All timestamps are stored in UTC. Convert only for display.
- Time ranges are start-inclusive, end-exclusive, matching FOCUS charge and
  billing periods (`ChargePeriodStart` up to but not including
  `ChargePeriodEnd`).
- Keep usage quantities with their units (`ConsumedQuantity` with
  `ConsumedUnit`). Never compare or add quantities with different units.

## FinOps for AI

- Make AI and machine-learning services easy to isolate (for example Amazon
  Bedrock and Google Vertex AI), using `ServiceName`, `ServiceCategory`, and
  tags. Keep the list of which services count as "AI" in one place, with a
  comment explaining the choice.
- Where billing data includes usage units for AI services (such as tokens,
  characters, or compute hours), calculate unit costs (cost per unit of
  usage), and label both the unit and the cost type.
- If the billing data does not contain a detail I ask about (for example
  per-request token counts), say so plainly rather than estimating it.
- Report how much AI spend is covered by tags (tagged cost as a share of
  total), since tagging is how FinOps attributes cost to teams and projects.

## The cost of getting cost data

Retrieving billing data can itself cost money. Keep this visible:

- Prefer the providers' scheduled billing exports (AWS Data Exports, Google
  Cloud billing export to BigQuery) over request-by-request APIs.
- Some APIs charge per request (for example the AWS Cost Explorer API). Log
  every such call and avoid unnecessary repeats.
- BigQuery charges by the amount of data a query scans. Before running a
  BigQuery query, do a dry run, log the estimated bytes to be scanned, and
  select only the columns and date range needed.

## Dashboard

- Every chart and table states which cost type, which date range, and which
  providers it covers.
- Show a "data as of" timestamp and the source files behind the current view.
- Include an expandable section showing the provenance events for the data on
  screen.
- Include an expandable section showing the SQL used for each chart, so I can
  learn from it and run it myself.
- Keep the existing expandable raw-data views.
- Prefer a clear, plain layout over visual polish.

## Logging specific to Sunstone

- Console at `INFO` level; full detail at `DEBUG` level in `logs/sunstone.log`.
- Every log message that describes data movement names the source,
  destination, row count, and size, in that order, using FOCUS terms.
- Log messages should read as plain sentences that teach me what is happening,
  for example: "Downloaded AWS FOCUS export for billing period 2026-10 from
  s3://bucket/path to data/raw/aws/... (48,210 rows, 12.4 MB)."

## Security and version control

- AWS credentials come from AWS named profiles; Google Cloud credentials come
  from the gcloud application-default login. Never put credentials in code,
  config files, or logs.
- `data/`, `logs/`, and `.env` are listed in `.gitignore`. Billing data contains
  account IDs and resource names and should not be committed.

## Suggested layout

```
sunstone/
  CLAUDE.md
  config.toml           # paths, billing periods, provider settings
  ingest_aws.py         # downloads from AWS
  ingest_gcp.py         # downloads from Google Cloud
  provenance.py         # writes and reads provenance events
  load.py               # loads raw files into PostgreSQL
  metrics.py            # every metric, defined once
  dashboard.py          # Streamlit front end
  logging_setup.py      # one place for logging configuration
  docs/glossary.md      # FinOps terms in plain English
  data/raw/aws/
  data/raw/gcp/
  data/provenance/events.jsonl
  data/sunstone.postgresql
  logs/sunstone.log
  tests/
```

This is a target, not an instruction to reorganize existing code. Propose
moves as a plan first.
