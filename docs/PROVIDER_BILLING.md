# Provider billing ingestion

Sunstone consumes provider charges as financial evidence. It keeps the provider's
`BilledCost` (invoice basis) and `EffectiveCost` (the provider's effective-cost
basis) separately. It does not estimate a bill from application tokens, assume
these two amounts are equal, or apportion project expenses to task runs.

## Choose usage or billing

Run these from the repository root with the virtual environment activated.
The commands use `src/sunstone/config/gcp_config.json` and discover the provider
export tables automatically.

| Command | Retrieves |
| --- | --- |
| `sunstone usage sync gcp` | Provider cost-and-usage records, including metered quantities, units, billed cost, and effective cost |
| `sunstone usage sync gcp --telemetry` | The same provider records, plus application evidence and Cloud Monitoring operational metrics |
| `sunstone billing sync gcp` | Provider billing records and financial totals, without operational telemetry |

Telemetry is **off by default**. Neither default command scans local application
files, queries `lab_ai_requests_v1`, calls Cloud Monitoring, or reads/writes
`fact_ai_usage`. The billing command has no telemetry option.

Get provider cost-and-usage for an export month:

```powershell
sunstone usage sync gcp --billing-period 2026-11
```

Also retrieve operational telemetry:

```powershell
sunstone usage sync gcp --billing-period 2026-11 --telemetry
```

Retrieve provider billing data only:

```powershell
sunstone billing sync gcp --billing-period 2026-11
```

Add `--ingest` to either command to apply pending database migrations and ingest
provider charges into `fact_cost`. Application telemetry is ingested into
`fact_ai_usage` only through the usage command with `--telemetry`:

```powershell
sunstone usage sync gcp --billing-period 2026-11 --telemetry --ingest
sunstone billing sync gcp --billing-period 2026-11 --ingest
```

Both commands read Google's provider cost-and-usage export as their financial
source. Their cost imports share the same source ID and snapshot key, so running
both does not duplicate the same charges. The usage command summarizes metered
quantities by service, SKU, unit, currency, and charge category. It never adds
different units or currencies together. The billing command summarizes monetary
amounts by currency. The original provider FOCUS records remain available in the
downloaded CSV in both workflows.

Omit the period option to use the current UTC month. For provider records the
period is the export's invoice billing month. With `--telemetry`, the same UTC
calendar month bounds operational activity. Delayed billing can place charges
in a different invoice month; the audit reports available period coverage.

## Optional operational telemetry

`--telemetry` adds three independent sources:

1. Local observed workload CSVs and manifests, including failed attempts and
   explicit counts of missing token measurements.
2. The existing `lab_ai_requests_v1` BigQuery table. Local and BigQuery replicas
   are deduplicated by request ID; conflicting records block telemetry ingestion.
3. Cloud Monitoring metrics for AI invocations/tokens/latency, API requests,
   Compute CPU/network, Storage bytes/requests, Pub/Sub publish requests, and
   BigQuery scanned bytes/query executions. Raw labels, timestamps, values, and distributions
   are preserved in `cloud-monitoring.json`, with a SHA-256 in the audit report.
   These service metrics are separate from per-request application records;
   they are not summed into application request counts or provider charges.

Cloud Monitoring uses its own read API and requires access to the Monitoring
API and time-series read permission, typically `roles/monitoring.viewer`.
The command does not enable APIs or change permissions. Empty results,
permission errors, unavailable regions, and truncated pagination are distinct.
The collector clamps the end time to the present and follows up to 10 pages per
metric (1,000 points per page). Incomplete results produce a partial audit,
preserve the received data, and do not masquerade as zero activity. Monitoring
aggregates stay in the downloaded JSON; `--ingest` imports request-level
application telemetry through the existing usage ingester.

References: [Cloud Monitoring time-series API](https://docs.cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.timeSeries/list)
and [Google model-serving metrics](https://docs.cloud.google.com/monitoring/api/metrics_gcp_a_b).

To check only saved application evidence, without contacting cloud or database
services, use the usage command with both explicit flags:

```powershell
sunstone usage sync gcp --billing-period 2026-11 --telemetry --local-only
```

`--local-only` requires `--telemetry` and cannot be combined with `--ingest`.

## Downloads, auditing, and refreshes

Usage runs create a new folder beneath `data/local/usage-audits/`; billing runs
use `data/local/billing-audits/`. Each prints the absolute paths of its report and
downloads. Without `--ingest`, commands read cloud data and write local files.
They do not execute workloads or manufacture financial charges.

Every run saves `audit.json` with the command, telemetry selection, discovered
standard/detailed/FOCUS tables, provider coverage, query SQL/parameters/job IDs,
processed/billed bytes, source schema gaps, errors, file hashes, and database
results. A nonempty provider export produces `provider-focus.csv` and its
metadata sidecar. With `--telemetry`, application evidence produces
`ai_usage.csv`, and Cloud Monitoring produces `cloud-monitoring.json`.
Application telemetry and Monitoring data are not FOCUS billing datasets.

The usage report separates `provider_usage` from `application_usage` and
`cloud_monitoring`. Default runs record `telemetry.status=NOT_REQUESTED`; they
make no assertion about whether operational activity occurred. Missing provider
records yield `PROVIDER_DATA_UNAVAILABLE` for usage or `BILLING_UNAVAILABLE` for
billing. A successful provider download yields `COMPLETE`. Errors yield exit
code 3 with `PARTIAL` or `ERROR` and a saved report. Empty but successful reads
return 0; automation should also inspect the provider/telemetry statuses.

The default **shared** billed-byte cap is 1 GB across all BigQuery queries in
one run. Add `--maximum-bytes-billed 104857600` for a 100 MiB cap. Monitoring
reads are separate API requests, not BigQuery queries. Table locations are
inferred automatically. `--billing-project` selects the project hosting the
provider exports; `--config`, `--output-dir`, and (with telemetry) `--usage-root`
select other configuration/evidence paths. Multiple visible FOCUS exports
require an explicit `--focus-table` choice.

The canonical provider source ID is
`gcp-focus:FULL_TABLE_ID:project=PROJECT_ID`, with stable snapshot key
`billing-month:YYYY-MM`. Both commands refresh that same scope. Do not manually
reimport the same charges under different source IDs or overlapping scopes.
An empty export never clears existing cost snapshots.

## Supported FOCUS data

The importer supports every column of the published FOCUS 1.0, 1.1, 1.2, 1.3,
and 1.4 datasets, with their version-specific names, types, nullability, and
enumerations. FOCUS 1.4 is the current published specification; 1.5 is a draft.

| FOCUS 1.4 dataset | Columns | PostgreSQL target |
| --- | ---: | --- |
| Cost and Usage | 65 | `sunstone.fact_cost` |
| Billing Period | 6 | `sunstone.focus_billing_period` |
| Contract Commitment | 30 | `sunstone.focus_contract_commitment` |
| Invoice Detail | 22 | `sunstone.focus_invoice_detail` |

Cost and Usage is also supported for 1.0–1.3, and Contract Commitment for 1.3.
The supplementary datasets remain separate: importing an invoice or a commitment
does not add its amount to `fact_cost` and count the expense twice.

The authoritative column catalog is bundled in
`src/sunstone/schemas/focus_catalog.json`, derived from the official release tags.
`scripts/update_focus_catalog.py` regenerates it for development. Ingestion never
downloads or silently changes a schema. The catalog includes attribution and
the specification's CC BY 4.0 license link.

The ingestion boundary is UTF-8 CSV, including BOM/CRLF files. All provider
`x_` extension columns and the complete original CSV record survive in
`source_payload`. Every standard field also has a typed SQL column. The existing
`provider_name` SQL column stores `ProviderName` through 1.2 and
`ServiceProviderName` from 1.3; `publisher_name` retains the older field.
PostgreSQL `numeric` and Python `Decimal` preserve small unit prices and costs
without rounding to the previous eight-decimal limit. SQL `NULL` represents an
empty nullable CSV value; zero remains zero. Credits, refunds, taxes,
adjustments, purchases, and usage charges are retained with their original
categories, signs, currencies, invoice periods, and commitment details.

**Full schema support is distinct from certifying a provider's conformance.**
`sunstone focus validate` checks mandatory columns, supplied conditional fields,
scalar types, UTC timestamps, finite decimals, enumerations, JSON objects, the
official 1.4 nested JSON schemas, and nondecreasing periods. It rejects malformed
rows and unsupported versions. Provider capability-dependent requirements,
accounting correctness, invoice reconciliation, delivery/completeness, and
cross-record/cross-dataset rules belong in the official FOCUS Validator and the
provider's conformance process. Run that validation before production imports;
Sunstone does not replace it or claim a schema check is certification.

Official references: [FOCUS 1.4 datasets](https://focus.finops.org/docs/specification/v1-4/datasets/),
[tagged specification source](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/tree/v1.4),
and [FOCUS Validator](https://github.com/finopsfoundation/focus_validator).

## Upgrade and import a provider file

Apply all pending migrations to the database selected by `DATABASE_URL`:

```powershell
sunstone db init
```

The command records each applied migration and is safe to repeat; previously
applied migrations are skipped. The `--ingest` workflow also calls this migration
runner automatically before importing. A read/download without `--ingest` does
not change PostgreSQL.

Migration `005_focus_billing.sql` adds the billing details, supporting tables,
and snapshot/batch metadata. Existing facts and their provenance are retained.
It widens cost precision and rebuilds the existing financial-summary view while
preserving its definition, owner, options, and explicit grants. Custom views
depending on that view must be handled in your own migration before upgrading;
PostgreSQL will refuse the dependent-view change rather than cascade-delete them.

No Sunstone columns need to be added to a real provider FOCUS CSV.

The following commands are templates: `provider.csv` and
`provider.metadata.json` are placeholder filenames for actual provider exports
you supply. Neither file is included in this repository or created by
`sunstone db init`. The version 1.4 example applies to a source that actually
emits FOCUS 1.4. For this project's GCP workflow, start with
[Read actual Google Cloud charges](#read-actual-google-cloud-charges) below;
that exporter produces a version 1.2 file.

```powershell
sunstone focus validate provider.csv --focus-version 1.4
sunstone billing load provider.csv --focus-version 1.4 --source-system provider-billing-account --snapshot-key billing-month-2026-11 --metadata provider.metadata.json
sunstone metrics explain UC-UNALLOCATED
```

`--metadata` is optional. It retains the entire JSON metadata sidecar, filename,
and SHA-256 in the ingestion batch, independently of the CSV fingerprint. For
Sunstone-generated exports, declared version, file hash, row count, and snapshot
mode must match the file being imported. Preserve both landing files for audit.

For supporting datasets:

```powershell
sunstone billing load invoice-detail.csv --dataset invoice-detail --focus-version 1.4 --source-system provider-billing-account --snapshot-key billing-month-2026-11
sunstone billing load billing-period.csv --dataset billing-period --focus-version 1.4 --source-system provider-billing-account --snapshot-key billing-month-2026-11
sunstone billing load contract-commitment.csv --dataset contract-commitment --focus-version 1.4 --source-system provider-contracts --snapshot-key active-contracts
```

Files without explicit business attribution land under `UC-UNALLOCATED`, with
no workload ID. Existing `x_SunstoneUseCaseId` / `x_SunstoneWorkloadId` extensions
can supply explicit attribution. `--use-case` and `--workload` override those
extensions for a source scope known to belong to that use case. A workload must
have a use case. Provider tags and project identity remain available for the
next allocation step; they do not automatically imply per-run attribution.

## Refresh semantics

All PostgreSQL CSV importers now use the same bulk write path: application
usage, legacy cost, labor, provider FOCUS costs, and the three FOCUS supporting
datasets. Each nonempty import streams its mapped records into a typed temporary
staging table through one buffered PostgreSQL `COPY FROM STDIN` operation.
Distinct use cases and workloads are registered with two set-based inserts,
where applicable. One `INSERT ... SELECT ... ON CONFLICT DO UPDATE` then writes
the complete staged fact set. There is no individual SQL insert or existence
lookup for each source record. Python still parses/transforms rows and encodes
the COPY stream; those iterations do not create per-row database round trips.

Staging, dimension registration, batch metadata, fact updates, and any scoped
snapshot deletion share the existing import transaction. COPY/constraint/merge
failures roll back the import. Temporary staging tables are dropped on commit
or disappear with the rollback. The ingestion connection must have autocommit
disabled and permission to create temporary tables. Curated dimension values
are preserved, and previously unknown workloads retain the first source row's
registration values.

Application usage, labor, and legacy cost CSVs bulk-upsert by primary key:
incoming values replace matching records and absent records are retained.
Provider FOCUS files are complete named snapshots, so their refresh also
removes records omitted from that same source scope, as described below.
Changing the SQL transport does not change the CSV transformation versions,
record identities, source hashes, or batch-provenance rules.

An import is a **complete replacement snapshot for a named source scope**.
For example, `source-system` can identify one provider export/account/project
filter and `snapshot-key` one invoice billing month. Keep both names stable for
refreshes. Use complete, nonoverlapping scopes and one authoritative feed per
charge population; importing the same charges through multiple feeds or
overlapping scopes will double-count them. Never pass a delta/correction-only
file as a complete snapshot.

Within one database transaction, Sunstone records a new batch, upserts the new
snapshot, and removes records omitted from the previous version of that same
scope. Other scopes and legacy costs are untouched. Concurrent imports of the
same scope serialize through a PostgreSQL transaction lock. A failure rolls
back the batch, dimensions, facts, and snapshot change together.

Stable content fingerprints plus occurrence numbers identify records. Two
identical provider rows remain two charges; importing the file again does not
make four. A corrected full snapshot replaces old values and omissions, rather
than accumulating superseded costs. An empty snapshot is rejected unless
`--allow-empty` explicitly authorizes clearing that scope.

Each successful refresh has its own ingestion batch, input count, source hash,
timestamp, declared FOCUS version/dataset, source system, snapshot key, and
transformation version (`focus-provider-snapshot-v1`). Facts point to their
latest batch. Earlier batch metadata remains; historical fact values and source
file bytes must be retained in the landing archive. This follows the existing
Sunstone provenance architecture.

## Read actual Google Cloud charges

The new exporter reads **Google's native FOCUS billing table**. It does not run
the workload or manufacture usage/cost records. Install `.[gcp]` and authenticate
with credentials that can query the billing export. Enable the FOCUS export in
Cloud Billing separately if it is not already configured; it uses a different
dataset/table from the detailed `gcp_billing_export_resource_v1_*` export.

Google currently documents FOCUS fields through version 1.2. Import that export
as 1.2; it is not relabeled 1.4. All available Google extensions, including
credits, project details, cost type, and export time, remain in the landing CSV
and `source_payload`. A sidecar records the query job, source schema/table,
billing month, subaccount filter, extraction time, processed/billed bytes,
record count, and CSV SHA-256.

The native preview table inspected in this project omits `BillingAccountName`,
`InvoiceIssuerName`, and `ServiceCategory`, which the standard requires as
columns. The exporter records this through the explicit source profile
`gcp-native-focus-1.2` and conformance warnings in its sidecar. When the paired
sidecar is supplied, ingestion permits only these named missing columns and
stores their values as SQL `NULL`. It does not infer an invoice issuer, invent
an account name, or classify an unknown service. Required amounts, timestamps,
and other validations still apply. This preserves Google's available data; it
does not make the provider's export fully FOCUS-conformant. Generic FOCUS imports
remain strict. Keep the sidecar with a native Google CSV for manual imports.

Put the actual fully qualified FOCUS table, the project billed for queries, and
the byte cap in the `[gcp]` section of `config.toml` (see `config.example.toml`),
or pass them as `--table`, `--query-project` and `--maximum-bytes-billed`.

The download first runs a free BigQuery dry run, logs how many bytes the query
would scan, and refuses if that is more than the cap. It then creates
`data/raw/gcp/2026-11/gcp-focus_2026-11_<download time>.csv` and its metadata
sidecar, and loads the file into PostgreSQL (with `--no-load`, it prints a
short `sunstone billing load <file>` command instead). The metadata file records the source system and
snapshot key, which stay the same every time a month is loaded, so that
reloading replaces the month's rows instead of adding to them.

```powershell
sunstone billing download gcp --billing-period 2026-11 --sub-account 'your-gcp-project-id'
sunstone metrics explain UC-UNALLOCATED
```

The query selects every field of each provider row for the exact invoice billing
month, optionally restricted by `SubAccountId`. It does not aggregate by day,
discard non-regular charges, expand credits into duplicate costs, or calculate
amortization itself. Query parameters and the maximum billed-byte limit
(`maximum_bytes_billed` in `config.toml`) bound the read. `--query-project` and
`--location` can select the query billing project/location. Each download
creates new files whose names include the download time, and an existing file
is never overwritten. If the rows match the last download of that month (in any
order), nothing new is saved unless you pass `--force`; BigQuery has no free way
to tell whether a month changed, so the query has still run. `--dry-run` runs
only the free dry run and saves nothing. Keep the same source/snapshot identifiers when
importing the same scope.

The export query can incur BigQuery charges. Normal imports and schema
validation use local files and PostgreSQL; they do not contact GCP. Billing rows
can arrive later than workload telemetry, and later refreshes can revise a
month. Provider effective-cost values are used as supplied, independently of
application token metrics.

Google references: [FOCUS export schema and table naming](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/focus-export)
and [Cloud Billing release notes](https://docs.cloud.google.com/billing/docs/release-notes).
For native non-FOCUS files, retain the architecture's official FOCUS Converter
boundary and import its output using the actual emitted version.

## Read actual AWS charges

AWS Data Exports is the AWS Billing feature that writes billing data as files
to an S3 bucket on a schedule. Sunstone downloads its **FOCUS 1.2** export in
**Parquet** format, keeps the files exactly as delivered, and prepares one CSV
per billing period for the same `sunstone billing load` importer.

### One-time setup

1. In the AWS Billing console, create a data export of the FOCUS table. Choose
   FOCUS version 1.2, file format Parquet, and **Overwrite existing data export
   file**. With "Create new data export file", AWS keeps every refresh in its own
   sub-folder; Sunstone skips those files, with a warning, because loading every
   version would count the same charges more than once.
2. Fill in the `[aws]` section of `config.toml` (copy `config.example.toml`):
   the named AWS `profile`, the S3 `bucket`, the export's S3 path `prefix`, its
   `export_name`, and `focus_version = "1.2"`. Credentials come only from the
   named profile in your AWS credentials file.
3. Allow that profile to list the bucket and read the export's files. A minimal
   IAM policy, with your bucket and prefix in place of the placeholders:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Action": "s3:ListBucket",
         "Resource": "arn:aws:s3:::YOUR-BUCKET",
         "Condition": {"StringLike": {"s3:prefix": "YOUR-PREFIX/*"}}
       },
       {
         "Effect": "Allow",
         "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::YOUR-BUCKET/YOUR-PREFIX/*"
       }
     ]
   }
   ```

   Without `s3:ListBucket` the listing fails with `AccessDenied`.
4. Install AWS support: `pip install -e ".[aws]"` (boto3 for S3, pyarrow for Parquet).

A new export can take up to 24 hours to deliver its first files.

### Download and load

```powershell
sunstone billing download aws --dry-run                  # check the current month; save nothing
sunstone billing download aws                            # the current month (UTC)
sunstone billing download aws --billing-period 2026-11   # one chosen month
sunstone billing download aws --no-load                  # download only, to inspect first
```

Each run downloads one billing month, the current month (UTC) unless
`--billing-period` names another. If the month's files are unchanged since the
last download (same ETags and sizes), nothing is downloaded unless you pass
`--force`. Otherwise the command:

1. **Lists** the export's Parquet files under
   `<prefix>/<export_name>/data/billing_period=YYYY-MM/` (the folder name is accepted
   in either case). `export_name` must be the export's name exactly as it appears in
   the AWS Billing console, which is also the name of its S3 folder.
2. **Lands** them byte-for-byte in a new folder,
   `data/raw/aws/2026-11/<download time>/`, as
   `aws-focus_2026-11_<download time>_part-00001.parquet` and so on. Each file's
   size is checked against S3, and its SHA-256 and row count are recorded. A
   download record, `aws-focus_2026-11_<download time>_download.json`, is
   written last; a folder without one is an unfinished download and is ignored.
3. **Prepares** `data/prepared/aws/2026-11/aws-focus_2026-11_<download time>.csv`
   and its metadata sidecar. The Parquet parts are joined in part order and must
   have identical columns. Decimals and floats are written in plain notation,
   timestamps in UTC ending in `Z` (timestamps without a time zone are read as
   UTC, as FOCUS requires), and maps such as `Tags` as JSON objects. The row
   count and the `BilledCost` and `EffectiveCost` totals per `BillingCurrency`
   must be identical before and after, and the CSV must pass the FOCUS 1.2
   ingestion check; otherwise nothing is prepared and the raw files are kept.
   Rows with missing values in key columns are counted in the log.

   AWS's FOCUS 1.2 export has one known gap: `ServiceSubcategory` is empty on
   every row, which FOCUS 1.2 does not allow. The check accepts that one gap
   through the `aws-native-focus-1.2` source profile, logs it as a warning, and
   records it as `ProviderConformanceWarnings` in the metadata file. The empty
   values are kept as AWS delivered them; nothing is filled in. Any other gap
   still fails the check. `sunstone billing load` reads the profile from the
   metadata file and applies the same rule.

A billing period counts as changed when its S3 keys, ETags, or sizes differ
from the latest download record. Unchanged periods are skipped; `--force`
downloads them again into a new folder. A period whose preparation failed
also needs `--force` once the cause is fixed, because its download record
already exists.

Each prepared file is loaded by default; after `--no-load`, load it with the
printed `sunstone billing load <file>` command. The metadata file records the source system
`aws-focus:<bucket>/<export_name>` and snapshot key `billing-month:YYYY-MM`; both
stay stable, so that reloading a month replaces its rows instead of adding to
them. An unchanged month loads its most recent prepared file again.

Exit codes: 0 success or unchanged, 1 error, 2 nothing to download yet (Click also
uses 2 for a mistyped command line).

S3 charges a small amount per list and get request, and data transfer out of
AWS can be charged beyond the free allowance. Unchanged billing periods are not
downloaded again.

The first real AWS export has not yet been downloaded in this project. AWS
documents conformance gaps in its FOCUS 1.2 table: among others,
`InvoiceIssuerName` and `PublisherName` might be null for certain charges, which
FOCUS 1.2 does not allow. Sunstone does not yet have an AWS source profile (like
Google's `gcp-native-focus-1.2`) that permits such documented gaps with
warnings, so a file containing them stops at the prepare step with the failed
checks listed, rather than loading partial data. The raw files are kept; once a
profile is added, rerun with `--force`.

AWS references: [What is AWS Data Exports?](https://docs.aws.amazon.com/cur/latest/userguide/what-is-data-exports.html),
[FOCUS 1.2 with AWS columns](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-aws.html),
and [its conformance gaps](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-aws-conformance.html).

## Provenance and logs for downloads

Both download commands record what they retrieved and wrote as provenance
events, one JSON object per line, in `data/provenance/events.jsonl`. Events from
one command share a run ID, which is also printed in the log, and each records
its source, destination, row count, size, SHA-256, FOCUS version, billing
period, duration, and success or failure. A preparation event lists the
download events it used. The file is append-only. `sunstone billing sync gcp`
records events for its FOCUS download; its audit queries do not yet record
events. Loading events into PostgreSQL is planned.

Progress is logged as plain sentences: `INFO` and above on the console, and
everything from `DEBUG` up in `logs/sunstone.log`, with times in UTC. Billing
data, the events file, and the logs are listed in `.gitignore`.

## Inspect the loaded evidence

`sunstone metrics explain USE_CASE` now includes the provider, service, SKU,
account, invoice, category, billed/effective amounts, source FOCUS version, and
existing source-file provenance. All columns and extensions can be inspected
directly in PostgreSQL:

```sql
SELECT c.cost_id, c.provider_name, c.service_name, c.sku_id,
       c.billing_account_id, c.sub_account_id, c.invoice_id,
       c.billing_period_start, c.charge_period_start, c.charge_category,
       c.billed_cost, c.effective_cost, c.billing_currency,
       c.pricing_quantity, c.pricing_unit, c.contracted_unit_price,
       c.tags, c.source_payload, b.source_filename, b.source_sha256,
       b.ingested_at, b.record_count, b.source_metadata
FROM sunstone.fact_cost c
JOIN sunstone.ingestion_batch b USING (ingestion_batch_id)
WHERE c.provider_snapshot_id IS NOT NULL
ORDER BY c.charge_period_start, c.cost_id;
```

Existing financial summaries continue to use effective cost grouped by billing
currency. Billing/invoice/commitment tables do not inflate those summaries.
Task allocation, estimates, unit economics, and dashboard cost panels are
subsequent work.

## Verification

`pytest` covers versioned schemas, all 65 cost fields, supplementary datasets,
credits and precision, provider extensions, metadata fingerprints, CSV shape,
duplicate billing rows, snapshot refreshes, and mocked BigQuery reads. Set
`SUNSTONE_TEST_DATABASE_URL` to a connection with `CREATE DATABASE` privilege
to include the live PostgreSQL tests. Those tests create and drop isolated
`sunstone_test_*` databases; they never modify the supplied database. Fixtures
are synthetic and exist only under `tests/`, not as real billing evidence.


Invoice-month selection uses the calendar month containing the provider's BillingPeriodStart, not equality with UTC midnight. Google can export starts such as November 1 07:00 UTC and ends such as December 1 08:00 UTC. Original boundaries remain unchanged in CSV and PostgreSQL. Operational telemetry still uses UTC activity-month bounds.

FOCUS ListCost is the undiscounted list-price cost; ContractedCost reflects negotiated pricing before credits. BilledCost is the invoicing basis after applicable discounts/credits, while EffectiveCost provides amortized cost attribution. Google's native export currently maps both BilledCost and EffectiveCost to cost plus credits. Free-trial credits may therefore reduce both to zero; zero-valued cost rows are retained, including provider credit details in the raw source payload.

The native Google 1.2 source profile also accepts observed lowercase `standard`/`committed` PricingCategory values and blank BillingAccountType/PublisherName with explicit conformance warnings. Original values remain in the downloaded CSV and source payload; no classification or publisher is invented. Strict generic FOCUS validation continues to reject these deviations.
