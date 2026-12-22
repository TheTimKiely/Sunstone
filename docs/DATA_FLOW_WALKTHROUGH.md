# Data flow walkthrough: from the CLI to the dashboard

A step-by-step guide to following one billing month of provider charges through Sunstone, for AWS
and Google Cloud, and checking it by hand at each step.

Every step is marked in the code with a `DATA FLOW step N` comment. To list them all in order:

```powershell
git grep -n "DATA FLOW" -- src
```

While a command runs, `logs/sunstone.log` has every detail (DEBUG level), and each retrieval or
transformation adds one line to `data/provenance/events.jsonl`. All events from one command share
a `run_id`.

## Overview

| Step | What happens | Where in the code |
| --- | --- | --- |
| 1 | The `sunstone` command starts | `pyproject.toml` → `src/sunstone/cli.py` `app` |
| 2 | Typer dispatches the download command | `cli.py` `download_aws_command`, `download_gcp_command` |
| 3 | Settings are read | `config.toml` `[aws]` / `[gcp]`, `.env` → `src/sunstone/config.py` |
| 4 | Authentication | AWS: `aws_focus.s3_client_for_profile`. Google Cloud: `bigquery.Client` in `gcp_focus.download_gcp_focus_export` |
| 5 | Request to the provider | AWS: S3 ListObjectsV2 (`aws_focus.list_export_files`). Google Cloud: BigQuery dry run, then the query |
| 6 | Download, saved unchanged | AWS: `aws_focus._download_export_file` → `data/raw/aws/`. Google Cloud: `gcp_focus._write_landing_files` → `data/raw/gcp/` |
| 7 | Prepare (AWS only) | `aws_focus.prepare_billing_period` → `data/prepared/aws/` |
| 8 | Load into PostgreSQL | `sunstone billing load` → `cli._load_focus_file` → `provider_billing.ingest_focus` → `bulk.bulk_upsert` |
| 9 | Dashboard reads the data | `src/workloads/metrics_dashboard/ai_value_dashboard.py` → `dashboard_data.load_company_tables` → `sunstone.company_tables.read_company_tables` |
| 10 | Totals are calculated | `app_pages/*.py` → `answers.py` → `value_calculations.py`; `ai_value_metrics.py` and `src/sunstone/metrics.py` for spend |
| 11 | Check that the data is current and complete | `sunstone billing check` → `src/sunstone/billing_status.py` |

## Step 1: the command starts

`pyproject.toml` has `sunstone = "sunstone.cli:app"`. `cli.py` builds a command tree from
sub-apps with `add_typer`, following `sunstone <data area> <action> <provider>`: for example
`billing` → `download` → `aws`. Each word is a level with its own `--help`.

Inspect: `sunstone --help`, then `sunstone billing --help`, then
`sunstone billing download --help`.

## Step 2: dispatch

```powershell
sunstone billing download aws --billing-period 2026-10
```

```powershell
sunstone billing download gcp --billing-period 2026-10
```

Typer calls `download_aws_command` or `download_gcp_command` in `cli.py`. Both take the same
options and print the same messages:

- `--billing-period YYYY-MM`: one month per run. Left out, it is the current month (UTC).
- `--dry-run`: only check what would be downloaded; save nothing.
- `--force`: save the month again even if it is unchanged since the last download.

Each one starts a `ProvenanceRun`, which gives the run its `run_id`. Exit codes: 0 success or
unchanged, 1 error, 2 nothing to download yet.

## Step 3: settings

- `config.toml`, `[aws]`: bucket, export name, AWS profile, FOCUS version. Read by
  `config.load_aws_data_export_settings`.
- `config.toml`, `[gcp]`: BigQuery table, query project, `maximum_bytes_billed`. Read by
  `config.load_gcp_billing_export_settings`.
- `.env`: `DATABASE_URL` and the optional `SUNSTONE_*` folder overrides. Read by `Settings.from_env`.

Inspect: open `config.toml` and check the section for the provider. Never paste its contents
anywhere public.

## Step 4: authentication

Sunstone holds no credentials itself.

- **AWS:** `boto3.Session(profile_name=...)` uses the named profile from `~/.aws/config`, either
  from `~/.aws/credentials` or an SSO login (`aws sso login --profile <name>`).
- **Google Cloud:** `bigquery.Client` uses the application-default login
  (`gcloud auth application-default login`).

Inspect: `aws sts get-caller-identity --profile <name>` and `gcloud auth application-default print-access-token`
(this only checks that a login works; don't share the token).

## Step 5: the request to the provider

- **AWS:** one S3 `ListObjectsV2` request on `s3://<bucket>/<prefix>/<export name>/data/`. The
  files are grouped by billing period. If the month's files match the last download record
  (same ETags and sizes), nothing is downloaded unless you pass `--force`.
- **Google Cloud:** first a free dry run that reports the bytes the query would scan. The query is
  refused if that is over `maximum_bytes_billed`. Then the real query, for one billing month,
  with the same byte cap enforced by BigQuery. BigQuery has no free way to tell whether a month
  changed, so if the rows match the last download (in any order), nothing is saved unless you
  pass `--force`; the query has still run and been billed.

Inspect: in `events.jsonl`, find the `api_request` events for your `run_id`. They show `source`
(the S3 URI or BigQuery table) and `request_parameters`.

## Step 6: download, saved unchanged

- **AWS:** each Parquet file is streamed with S3 `GetObject` into a new folder,
  `data/raw/aws/<billing period>/<download time>/aws-focus_<billing period>_<download time>_part-NNNNN.parquet`.
  A `..._download.json` record lists every file, its size and its SHA-256.
- **Google Cloud:** the query result is saved as
  `data/raw/gcp/<billing period>/gcp-focus_<billing period>_<download time>.csv`, with a
  `.metadata.json` file beside it.

Files in `data/raw/` are never changed afterwards.

Inspect: the `file_download` event's `sha256` should match the file
(`Get-FileHash <file> -Algorithm SHA256`), and its `row_count` and `size_bytes` should match too.

## Step 7: prepare (AWS only)

`prepare_billing_period` joins one download's Parquet files into a single CSV at
`data/prepared/aws/<billing period>/aws-focus_<billing period>_<download time>.csv`, with a
`.metadata.json` file. It does not change any values. It checks that the row count, and the
`BilledCost` and `EffectiveCost` totals per `BillingCurrency`, are the same before and after,
and writes nothing if they differ. Rows with missing key values are counted and logged.

Google Cloud skips this step: the landed CSV is already in the shape the loader expects.

Inspect: the `transformation` event. Its `inputs` are the `event_id`s of the step 6 downloads.
That is the lineage. The log has the before-and-after totals.

## Step 8: load into PostgreSQL

The download command loads the file itself by default. After `--no-load`, run the
short command it prints:

```powershell
sunstone billing load '<prepared or landed CSV>'
```

The file name is enough because the download saved a metadata file beside the CSV
(`<CSV>.metadata.json`) that records the FOCUS version, the source system
(`aws-focus:<bucket>/<export>` or `gcp-focus:<table>:project=<id>`) and the snapshot
key (`billing-month:YYYY-MM`). `cli._values_from_metadata` reads them.

What happens:

1. **`cli.billing_load_command`:** passes the file to `_load_focus_file`, which opens
   PostgreSQL through `db.connection`, using `DATABASE_URL`.
2. **`provider_billing.ingest_focus`, checks:**
   - the CSV is validated against the FOCUS catalogue for that version (`focus_dataset.validate_focus_data`)
   - the metadata file's `SourceSha256`, `RecordCount` and `FocusVersion` must match the CSV
3. **`provider_billing.ingest_focus`, the writes, in one transaction:**
   - one row in `sunstone.ingestion_batch` (file name, SHA-256, row count, metadata)
   - one row per billing scope in `sunstone.provider_billing_snapshot`
   - every charge upserted into `sunstone.fact_cost` by `bulk.bulk_upsert`. Each FOCUS column is
     parsed to its SQL type, and the raw row is kept in `source_payload`.
   - then the older rows of the same snapshot are deleted, so loading a month twice never
     duplicates it.
4. **Source system and snapshot key:** the `--source-system` (`aws-focus:<bucket>/<export>` or
   `gcp-focus:<table>:project=<id>`) and the `--snapshot-key` together name the scope that gets
   replaced.
5. **Use case:** charges without a Sunstone use case are given `use_case_id = 'UC-UNALLOCATED'`.

Inspect: these queries compare totals with the provider console (reconciliation).

```sql
SELECT source_filename, source_sha256, record_count, ingested_at
FROM sunstone.ingestion_batch
ORDER BY ingested_at DESC
LIMIT 5;

-- Billed cost per billing month, source and currency
SELECT source_system,
       date_trunc('month', billing_period_start) AS billing_period,
       billing_currency,
       count(*) AS charge_rows,
       sum(billed_cost) AS billed_cost,
       sum(effective_cost) AS effective_cost
FROM sunstone.fact_cost
WHERE provider_snapshot_id IS NOT NULL
GROUP BY 1, 2, 3
ORDER BY 2, 1;
```

6. **Provenance:** after the load, `provenance.record_file_load` writes one `file_load` event:
   - `source`: the CSV
   - `destination`: `sunstone.fact_cost`
   - `row_count`, `size_bytes`, `sha256`, `billing_period`, `status`, and `error_message` if it failed
   - `inputs`: the earlier event that wrote this exact file (same path and SHA-256), so the
     lineage runs `api_request` → `file_download` → `transformation` (AWS) → `file_load`

   `sunstone billing sync gcp --ingest` records the same event. A source system that is not
   `aws-focus:` or `gcp-focus:` gets no event, and a WARNING in the log says so.

Inspect: the `file_load` event's `sha256` equals `ingestion_batch.source_sha256` for the batch
it loaded. Follow its `inputs` back through `events.jsonl` to the provider request.

## Step 9: the dashboard reads the data

The dashboard, **AI spend: what we get for it** (see [the dashboard guide](DASHBOARD.md)), is
started with:

```powershell
scripts\run_ai_value_explorer.bat
```

1. `src/workloads/metrics_dashboard/ai_value_dashboard.py` sets up the six pages in
   `app_pages/`: Summary, Spend, Use cases, Sales and renewals, Contracts, and How we worked this
   out.
2. `dashboard_data.load_company_tables` reads every table the calculations use through
   `sunstone.company_tables.read_company_tables`: one read-only `SELECT` per table, each
   shown on its page under "SQL behind this view". The bill comes from the view
   `sunstone.v_cost_allocated`, so every charge arrives with its division: by its own tags,
   then by an allocation rule, otherwise Untagged. The result is cached for five minutes.
3. The pages that answer the five questions take the whole company since AI started
   (`dashboard_data.whole_company_in_ai_period`). Only the Spend page has filters (months,
   divisions, providers), which `dashboard_data.spend_tables` applies.

## Step 10: totals are calculated

The pages only lay out results. The five answers come from the rules in
`src/sunstone/metric_core/value_calculations.py`, which `answers.py` puts together and
words; spend comes from `ai_value_metrics.py`; and the billing figures on the How we worked
this out page come from the provider billing metrics in `src/sunstone/metrics.py`. Each one's
docstring gives its formula, cost type and why it matters:

| On the How we worked this out page | Metric in `metrics.py` |
| --- | --- |
| Cost by provider | `cost_by_provider` |
| Cost by charge category | `cost_by_charge_category` |
| Usage before credits, by service | `usage_cost_by_service` |
| Allocation coverage | `allocation_coverage` |

They sum exactly with `Decimal` (`exact_decimal_sum`), refuse rows in more than one currency,
keep credits negative, and give "not available" (None) rather than 0 when nothing is
reported. Charts convert to floats only for drawing; the tables show the exact amounts.

Inspect: each provider's row in Cost by provider should equal the step 8 SQL for the same
month and currency.

## Step 11: check that the data is current and complete

```powershell
sunstone billing check
```

For each provider and billing month loaded in PostgreSQL, `billing_status.py`
reports:

- **Status:** Open (the billing period has not ended), Awaiting invoice (ended,
  but `InvoiceId` is still empty) or Invoiced. Open and Awaiting invoice numbers
  are provisional.
- **Data through:** the latest `ChargePeriodEnd`, which shows how recent the
  charges are.
- **Completeness:**
  - the rows in `sunstone.fact_cost` still match the row count the load recorded
  - rows and `BilledCost` match the loaded file on disk
  - days of the month with no charges are listed
- **Currentness:** whether the loaded file is the newest download, and for AWS
  whether S3 holds an export that has not been downloaded. Listing S3 costs a
  fraction of a cent and is recorded as an `api_request` event; `--offline` skips
  it. S3 is listed whenever `config.toml` has an `[aws]` section, so a month AWS
  has delivered but nobody has loaded shows as Not loaded. The check never
  queries BigQuery, because every query is billed; instead, an open month whose
  newest charge is more than two days old gets a note to check with `--dry-run`.
- **BilledCost per currency**, to compare with the provider's billing console
  (reconciliation).

Each finding is OK, Attention or Info. Exit codes: 0 everything consistent, 1
error, 3 something needs attention. Each Attention line names the command that
fixes it.

## The example company's data

The example company's operations and bill reach the same tables by another road, simulated a
week at a time rather than downloaded:

```powershell
sunstone example advance
```

1. `company_simulation/advance.py` simulates each complete week not yet written
   (`week.simulate_week`), from the state the week before saved, and writes it to
   `data/raw/synthetic/weeks/<week>/`: one CSV per table and `state.json`. Each file gets a
   `file_generation` provenance event with the company seed, the week, and the checksums of the
   starting state and of the simulation's code.
2. `company_simulation/assembly.py` puts the weeks together into the company's tables in
   `data/prepared/synthetic/<time>/`, each with a `transformation` event whose inputs are the
   weekly files it was made from.
3. `example_company.load_example_company` loads the tables; `prepare_focus_bill` and
   `load_focus_bill` turn the bill into FOCUS 1.2 files and load them as steps 7 and 8 load a
   provider's bill. Each load gets a `file_load` event linked to the file's transformation.

Three of the weekly files carry the parts of the total cost of AI that are not on the AI
vendor's bill, each from the source a real company would use:

- `timesheet_entries.csv` → `sunstone.fact_timesheet`: a person's week can have more than one
  line. Training is on the AI training time code (`PRJ-AI-01`) and looking after the AI tools on
  Looking after the AI tools (`PRJ-AI-02`); the usual line is reduced by those hours, so the
  week's hours stay the same.
- `ai_work_items.csv` → `sunstone.fact_ai_work_item` (`sql/014_ai_work_items.sql`): the
  engineers' Jira issues for building and looking after each use case, each naming its use case,
  with the hours logged. They are kept out of the pieces of work and the hours saved.
- `billing_charges.csv`: the cloud bill now has a search index and logs for the use cases
  (cloud services that support AI), each charge tagged with its use case. They reach
  `sunstone.fact_cost` with the rest of the bill.

The dashboard's `total_cost_of_ai.py` reads all three, with each person's hourly cost from
`sunstone.dim_person`.

Beside the tables, the assembly writes `generation_summary.json`: the seed, the rule it was
chosen by, the value drivers drawn for each use case, and the verdict the dashboard's rules give
each use case. `validate_synthetic_data.py` recomputes the verdicts from the files and checks
that they match.

Inspect: on the dashboard's How we worked this out page, choose a table under "Where each
table's data came from" to follow a row's file back through its assembly to the weekly files
and the seed.

## Known gaps

1. Fixed: the dashboard shows AWS, Google Cloud and the company's own bill from PostgreSQL.
2. Fixed: the dashboard reads only PostgreSQL; no page reads files on disk.
3. Fixed: loading (step 8) records a `file_load` provenance event linked to the file's earlier
   events.
4. Fixed: every dashboard figure is defined once, in `src/sunstone/metrics.py` or the dashboard's calculation modules.
