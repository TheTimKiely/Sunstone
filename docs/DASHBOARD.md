# Workload Inspector

Workload Inspector is an implementer dashboard for the GCP document-triage workload. It follows each recorded run from its input documents through Cloud Storage, Gemini, Pub/Sub, and BigQuery. It displays captured payloads alongside measured usage, timing, and provider identifiers.

The dashboard lives under [`src/workloads/dashboard`](../src/workloads/dashboard). It observes existing runs; opening or refreshing it does not execute a workload or submit inference requests.

## Start locally

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dashboard,gcp]"
.\.venv\Scripts\python.exe -m streamlit run src/workloads/dashboard/app.py
```

Open the local address printed by Streamlit. No GCP credentials are needed to inspect captured local run files. Cloud reads use the same Application Default Credentials as the workload, and happen only when you request them in the dashboard.

By default the dashboard discovers run directories beneath `data/local/gcp-workloads`. You can change the run folder in the sidebar or set it before launching:

```powershell
$env:SUNSTONE_RUNS_DIR = "C:\path\to\gcp-workloads"
.\.venv\Scripts\python.exe -m streamlit run src/workloads/dashboard/app.py
```

If there are no recorded runs, the dashboard shows an empty state. It does not create simulated runs to fill the screen. Run the [real GCP workload](GCP_WORKLOAD.md) separately when you want new observations:

```powershell
.\.venv\Scripts\python.exe src/workloads/gcp/gcp_ai_workload.py --execute --documents 1
```

That command performs real GCP operations and can incur charges. It is not run by the dashboard.

## Inspect a run

Choose a run in the left navigation. The main view combines:

- Run status, project/model identifiers, task counts, observed token usage, latency, and transferred document bytes.
- A processing flow and recorded operation timings, including failures and partially completed work.
- A task overview and document-level inspection with input content, the complete recorded Gemini request, returned response, and provider usage metadata.
- Storage object locations/generations, hashes, Pub/Sub delivery references, and BigQuery table/job identifiers.
- Submitted BigQuery data and recorded query verification, with explicit cloud reads available when you need to inspect the provider's current data.

The core payloads and metrics are visible together rather than hidden behind a series of pages. Additional raw evidence remains available for troubleshooting. Times use the labels shown in the dashboard; the workload records timestamps in UTC.

Automatic refresh rereads local evidence. It never reruns a model call and does not repeat a cloud query merely because the screen refreshed. Use the sidebar refresh control to discover newly created runs.

## New and older runs

New instrumented runs record individual operation start/end timestamps and durations, together with local artifact snapshots. These include the uploaded text, downloaded text, application-level Gemini request, actual Gemini response, published result payload, submitted BigQuery rows, and verification results.

Older manifests remain viewable, including failed runs. If an older run did not capture a timestamp or payload, the dashboard labels it as unrecorded. It does not infer a download time from an inference timestamp or recreate a prompt and present it as historical evidence. A newly executed run is needed to capture the added details.

The uploaded/downloaded document byte counts describe those specific UTF-8 payloads. Prompt bytes and the application-level JSON request snapshot are separate measurements. Neither is presented as the exact SDK HTTP wire size or encrypted network traffic volume.

## Read cloud evidence explicitly

The dashboard can read a selected GCS object and query this run's recorded BigQuery rows when you click the corresponding read control. These operations require valid credentials and resource permissions. They do not upload, publish, delete, or invoke Gemini.

BigQuery reads are filtered to the selected run and use a query-byte cap; they can still incur query charges. Results remain in the current dashboard session so a local refresh does not silently repeat the request. A GCS read returns the selected object content and its measured byte count/hash. A newly performed read is current evidence, not proof of the exact time an earlier workload downloaded the object.

The existing GCP setup and IAM prerequisites are described in [GCP_WORKLOAD.md](GCP_WORKLOAD.md). Access to the dashboard should be restricted to people allowed to read the documents and prompts it displays. Keep local run artifacts out of version control, as the repository's `data/local/` ignore rule already does.

## Usage and billing remain separate

Token counts and model responses come from actual API observations. A synthetic-input marker means the business document was a mock example; it does not mean the model usage was fabricated.

The dashboard does not invent billed cost from token counts. Provider charges remain unavailable until the appropriate Cloud Billing evidence has been retrieved. BigQuery job bytes describe that job, not the whole pipeline's invoice. Use the billing-export procedure in [GCP_WORKLOAD.md](GCP_WORKLOAD.md) to reconcile actual provider usage and charges after export arrives.

## Verification

Dashboard behavior is covered by Streamlit `AppTest` tests. Backend tests exercise manifest parsing, missing measurements, artifact path safety, and cloud-read helpers with mocked clients. Workload tests verify that captured stages and payloads correspond to the operations actually attempted. These local tests do not call GCP.


## Provider usage, billing, and service telemetry

Top navigation includes Usage, Billing, and Telemetry & audits. Usage shows provider quantities by service/SKU/unit, daily costs, application attempts/tokens/latency, and Cloud Monitoring service charts. Billing shows billed and effective cost by day and service, separated by currency, with exact source records and ingestion provenance. Missing billing stays unavailable rather than becoming zero.

Choose downloaded audit snapshots (default) or read-only PostgreSQL imports. Project and month filters apply to both. Refresh reloads cached evidence. Repeated downloads are snapshots and are never added together. Legacy application imports without project identity are excluded with a warning; reimport with the command below to attach project identity.

```powershell
sunstone usage sync gcp --billing-period 2026-11 --telemetry --ingest
sunstone billing sync gcp --billing-period 2026-11 --ingest
```

Use the desired month and configured GCP project. The command cards on each page show the applicable import command. Without `--ingest`, downloads remain viewable as audit snapshots. Dashboard source selection itself never ingests or applies migrations.

Optional telemetry covers selected metrics for AI invocations/tokens/latency, completed API requests, Compute CPU/network bytes, Storage bytes/API requests, Pub/Sub publishing, and BigQuery query executions/scanned bytes. This is selected service coverage, not every GCP product or metric. Each metric has its own unit and resource/label series. Raw CPU fractions remain fractions; gauges are samples, delta counts cover provider intervals, and distribution values are means. No rates, percentiles, financial costs, or task allocations are inferred from these samples.

The coverage table distinguishes FOUND, EMPTY, ERROR, TRUNCATED, and NOT COLLECTED. Older AI-only snapshots require a fresh `--telemetry` download for additional services. Empty metrics do not establish that a service had no usage. Provider export records cover all services present in that export, independently of telemetry coverage. Monitoring downloads remain audit JSON evidence rather than AI fact rows; no infrastructure samples are mislabeled as AI requests.


After updating dashboard Python modules, restart the Streamlit server (Ctrl+C, then repeat the launch command). Browser refresh and Refresh data reload evidence but may retain previously imported Python modules in a long-running server. A PostgreSQL error mentioning allowed `%s`, `%b`, `%t` placeholders can indicate a server still running the older literal-percent query; the current reader passes the LIKE pattern as a bound parameter.


## Overview-first pages

Usage, Billing, and Telemetry keep project/month/source/refresh controls in the sidebar. Billing leads with billed, effective and list cost plus service coverage, then a daily comparison and ranked horizontal service bars. Small costs use labeled micro-currency units; compact overview values are rounded, while exact values remain in metric help, service totals, and source records. Existing billed/effective colors, dash patterns, and marker shapes are preserved.

Usage leads with all-service coverage and separate service/SKU/unit quantities, followed by a selected-meter trend and AI application observations. Provider line-item counts indicate coverage, not request volume. Missing quantities are explicitly counted. Telemetry leads with collection-health metrics and six-service coverage, then service-filtered charts in two columns. Each chart compares resource series without summing them; by default up to four series are visible, and the Series control selects others. Monitoring has its own snapshot time, independently of the provider source selection.

“Add or refresh this data” is collapsed at the bottom of each page. Full fact records, request latency details, monitoring evidence, and audit history are also collapsed and load when opened. Expanding details preserves hashes, original amounts, labels and ingestion provenance. Viewing or filtering pages never initiates new GCP collection or writes to PostgreSQL.


## AWS and Google Cloud together

The Billing and Usage pages have a **Providers** checkbox for Google Cloud and AWS, and an
optional AWS account ID. AWS data exists only in PostgreSQL, so the AWS checkbox works with
the **PostgreSQL imports** data source (the Billing page's default).

- **Billing, Data status:** the `sunstone billing check` results for the month: each
  provider's status (Open, Awaiting invoice, Invoiced), how recent its charges are, when it
  was loaded, its rows, and whether anything needs attention. **Check details** lists every
  finding with the command that fixes it. The page does not list S3; run the command for
  AWS exports not yet downloaded.
- **Billing, Cost by charge category** and **Usage before credits, by service:** what credits
  hide. AWS records credits as Credit rows; Google Cloud records free-tier discounts as
  negative Usage rows.
- **Usage, Consumed quantity:** a Provider column keeps AWS and Google Cloud quantities apart.
- **Usage, Amazon Bedrock usage from CloudWatch:** calls and tokens per model from
  `sunstone usage download aws`, and daily input and output tokens for one model. This is
  measured usage, not cost, available within minutes and separate from the bill.

## Cost estimates

The Cost estimates page calculates costs on demand using dated public prices, independently of billed/effective totals. Switch between AI model calls and provider-metered usage; these scopes are never summed. Charts show the known estimate over time and by run/model or service, with coverage counts and explicit unpriced records. Estimate sections also appear in Usage and Billing. Retrieve prices with `sunstone pricing sync gcp --billing-period 2026-11`, then Refresh data. See [Pricing and estimates](PRICING.md) for historical coverage, assumptions, units, missing SKUs and tier limitations.

## Department allocation

Allocation leads with **Allocation method** and **Department** (All departments or one department). Its main table and bar chart show Finance, HR, IT, Operations, Sales and Unallocated. Configured department names remain visible even without requests. Dollar amounts are ordinary USD, including sub-cent costs; no micro-USD scaling is used on Allocation. Four cards show full-scope reported, assigned and unallocated cost plus unallocated percentage. The table explains whether a department has no recorded requests, recorded usage with no assigned provider cost, or linked costs. Request counts deduplicate local and imported IDs; local data never changes financial allocation inputs. The optional time chart, plain method-comparison table, advanced settings and source evidence are collapsed. See [Allocation experiments](ALLOCATION.md).

Allocation distinguishes pending cost from a source-backed zero. A readiness banner shows requests with linked input/output charge evidence, along with the latest request, relevant provider charge window and last pull time. The department table and request-readiness chart use the same rows; a dollar chart is suppressed until a department has an evidenced assignment. Partial assignments remain marked partial. **Sync provider charges and telemetry** performs the existing bounded GCP download and PostgreSQL ingestion only on an explicit click. It clears caches and re-evaluates request evidence; a successful pull can still leave charges pending. Page refreshes never run collection. Per-request trace details retain the source charge IDs and reason for an unmatched request.

The Windows launcher pins the dashboard to `http://127.0.0.1:8502/allocation`. It fails if that port is occupied instead of falling back to another port. When updating imported dashboard helper modules, restart that existing instance; opening another server on a different port can leave the browser showing older code.

## Source labels and freshness

Sections carry consistent source badges: **Application usage** for workload-recorded requests and model measurements, **Provider-reported cost** for billing-export charges, **Usage-to-cost reconciliation** for matching those sources, and **Estimated cost** for usage multiplied by dated prices. Provider-metered quantities use **Provider-reported usage**, while Cloud Monitoring uses **Provider operational telemetry**. The badges describe the source and meaning of the data, not whether collection or reconciliation is complete.

Each section shows relevant timestamps independently: latest application activity, provider charge/usage period end, last downloaded/imported evidence, or price retrieval time. Local run artifacts show their last saved time. A recent download or database read never substitutes for a recent activity or charge period. Unknown dates remain **Not available**. Dates use the browser timezone, with `SUNSTONE_DISPLAY_TIMEZONE` (default America/New_York) as fallback. Allocation columns also identify their source in help text, and unmatched requests retain the prominent **Usage recorded; provider cost pending** status. The synthetic example remains explicitly marked as illustrative evidence.

## Usage terminology

Usage uses the FOCUS dimensions **Service Name** and **SKU ID**, and the consumption fields **Consumed Quantity** and **Consumed Unit**. The **Cloud services** card counts service names; **SKUs reported** counts distinct nonempty SKU IDs. **Cost and usage line items** counts rows in the provider export, including charge, credit and adjustment rows. It is not a request count or a measure of resource consumption. **Application requests** comes from workload telemetry independently of the provider export.

**Consumed quantity by service and SKU** shows how much was used in the provider's consumed unit, such as bytes, seconds or tokens. Service/SKU/unit combinations remain separate even if one SKU is reported with different unit strings. **Rows without quantity** includes quantities that are unavailable or inapplicable to the charge; it does not automatically indicate a data-quality failure. **Consumption over time** uses the same Consumed Quantity field, with estimates clearly identified separately. These aggregate card titles are report labels derived from FOCUS fields, not additional standardized FOCUS columns.

Definitions: [Service Name](https://focus.finops.org/docs/specification/v1-4/columns/cost-and-usage/service-name/), [SKU ID](https://focus.finops.org/docs/specification/v1-4/columns/cost-and-usage/sku-id/), [Consumed Quantity](https://focus.finops.org/docs/specification/v1-4/columns/cost-and-usage/consumed-quantity/), [Consumed Unit](https://focus.finops.org/docs/specification/v1-4/columns/cost-and-usage/consumed-unit/).
