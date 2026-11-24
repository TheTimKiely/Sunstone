# Run a real GCP document-triage workload

The original workload already uploaded bytes to Cloud Storage, published Pub/Sub messages, and loaded and queried BigQuery. Those were real resource operations. Its AI token counts, latency, and success values were invented; no model was called.

The updated workload uses mock complaint documents as input and performs real Gemini inference through Vertex AI. The input text can be synthetic while the resource activity, API responses, measured latency, and reported token usage are real. It does not require RAG, embeddings, a vector database, a new VM, or a deployed model endpoint.

## What executes

For each selected document, an executed run uploads the text to the configured bucket, downloads the stored bytes, sends those bytes to Gemini for complaint classification and a brief summary, uploads the actual response, and publishes the processing result to the configured Pub/Sub topic. It then loads observed telemetry into its own BigQuery table and queries that run with query caching disabled and a byte limit. Publishing demonstrates a producer; it does not imply that a subscriber processed the message.

The new telemetry table is `lab_ai_requests_v1`. It is separate from the older `lab_requests` table containing synthetic AI measurements. The script does not erase or rewrite historical telemetry or provider billing exports. Objects and messages created by an executed run remain in GCP according to the existing resource retention settings.

## Install and configure

From the repository root, with the virtual environment activated:

```powershell
python -m pip install -e ".[gcp]"
gcloud auth application-default login
```

The Google Python clients use [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/provide-credentials-adc). A `gcloud auth login` session alone does not configure those credentials. A managed environment can instead use its attached service identity or workload identity; avoid placing credential contents in config or source files.

The default resource config is [`src/sunstone/config/gcp_config.json`](../src/sunstone/config/gcp_config.json), resolved from the script's location rather than the shell's working directory. It specifies:

| Config key | Purpose |
|---|---|
| `gcp_project` | Existing project where requests and jobs execute |
| `gcp_bucket` | Existing private bucket for input and response objects |
| `gcp_topic` | Existing Pub/Sub topic for actual result messages |
| `gcp_workload_dataset` | Optional existing dataset for workload telemetry |
| `gcp_billing_dataset` | Existing dataset used when `gcp_workload_dataset` is absent; this name does not enable billing export |
| `gcp_vertex_location` | Vertex endpoint location, default `global` |
| `gcp_model` | Gemini model ID, default `gemini-3.5-flash-lite` |

Use `--config` for another JSON file. `--model` and `--location` override the configured Vertex settings. The default model and location follow the current [Gemini 3.5 Flash-Lite model documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-5-flash-lite); availability, permissions, and quotas still need to be valid in your project. A global endpoint is not a regional processing guarantee.

Your project must have billing linked and these APIs enabled:

```powershell
gcloud services enable storage.googleapis.com pubsub.googleapis.com bigquery.googleapis.com aiplatform.googleapis.com --project=YOUR_PROJECT_ID
```

API enablement requires separate administrative permission. The repository's GCP Terraform API list now includes `aiplatform.googleapis.com`, but editing Terraform does not apply that change. The workload does not run Terraform or enable services itself.

Grant the executing identity the required permissions on the intended resources, rather than project Owner or Editor. Typical predefined-role assignments are:

| Resource | Permissions or role |
|---|---|
| Vertex project | `roles/aiplatform.user` for model requests |
| Existing bucket | Object create/read access; `roles/storage.objectCreator` plus `roles/storage.objectViewer` cover new-object writes and reads. The metadata preflight also requires `storage.buckets.get`, granted through an appropriate bucket-scoped or custom role. |
| Existing topic | `roles/pubsub.publisher` plus `pubsub.topics.get` for metadata preflight; a topic-scoped viewer or custom role can supply the latter |
| Telemetry dataset | `roles/bigquery.dataEditor` for its telemetry table and load/read operations |
| Job project | `roles/bigquery.jobUser` |
| Quota project, when required by ADC | `roles/serviceusage.serviceUsageConsumer` |

A custom role can narrow these permissions further. Permission to read a billing export is separate from permission to write workload telemetry. The script does not grant roles or configure a billing account. See Google's [IAM roles reference](https://docs.cloud.google.com/iam/docs/roles-overview).

## Preview, then execute

The default invocation is a local plan. It does not create cloud clients, send requests, or fabricate usage rows:

```powershell
python src/workloads/gcp/gcp_ai_workload.py
```

To perform real operations for one document:

```powershell
python src/workloads/gcp/gcp_ai_workload.py --execute --documents 1 --max-output-tokens 256
```

To use your own local UTF-8 text documents:

```powershell
python src/workloads/gcp/gcp_ai_workload.py --execute --input-dir C:\path\to\documents --documents 3 --max-output-tokens 256
```

`--input-dir` reads `.txt` files and limits each document to 32 KiB. Without it, the workload supplies small mock complaint documents. Those mock inputs are marked `synthetic_input`; this flag does not mean the API usage measurements are fabricated. Only submit documents you intend to send to your configured GCP services.

The defaults are one document and 256 output tokens per request. The accepted limits are 1–20 documents and 32–2048 output tokens. `--max-query-bytes` defaults to 10 MiB and accepts values from 10 MiB through 1 GiB. These bounds limit work, not dollars: input tokens, model pricing, storage, network paths, Pub/Sub, BigQuery, and retries outside inference can affect the eventual bill. Model request failures or timeouts may still have consumed resources. The script does not automatically repeat inference calls; a rerun is a fresh run with a fresh ID.

The compatible `gcp_gen_ai_workload.py` entrypoint delegates to the same implementation. It no longer launches an alternative random-telemetry generator.

## Inspect evidence

Each executed run saves files below `data/local/gcp-workloads/<run_id>/` unless `--output-dir` changes the parent directory:

| File | Meaning |
|---|---|
| `manifest.json` | Run identity, resource identifiers, operation progress, provider job/message references, and verification results |
| `observed_usage.jsonl` | Observed request measurements and provider response metadata |
| `ai_usage.csv` | Sunstone-compatible usage records derived from the observed requests |

The run ID, document IDs, GCS object references, Pub/Sub message IDs, model response metadata, and BigQuery job IDs let you inspect actual operations. Token counts are copied from the model response's usage metadata, with unavailable values left missing. Latency is measured around the actual API call. Completion status is based on the actual response or failure, rather than a random success rate. Failure progress is saved locally; a partially failed run must not be treated as zero usage.

The output CSV uses `source_system=gcp-vertex-ai`. To load one completed run into Sunstone:

```powershell
sunstone validate data/local/gcp-workloads/RUN_ID/ai_usage.csv --domain usage
sunstone ingest usage data/local/gcp-workloads/RUN_ID/ai_usage.csv
sunstone metrics explain UC-COMPLAINT-TRIAGE
```

This gives the local CSV an ingestion batch, hash, and transformation version. The CSV and BigQuery telemetry remain application observations; neither establishes what Google ultimately billed. Do not import historical random AI measurements as observed model calls.

## Verify Google's billing evidence

Use `sunstone usage sync gcp --billing-period 2026-11` to retrieve provider cost-and-usage.
Add `--telemetry` to include local/application evidence and Cloud Monitoring
model-serving metrics. For provider billing data alone, use
`sunstone billing sync gcp --billing-period 2026-11`. See
[Provider billing ingestion](PROVIDER_BILLING.md) for downloads, auditing, and
optional database ingestion. Operational telemetry is off by default.

The provider is responsible for metering and billing. Configure [Cloud Billing export to BigQuery](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-setup) on the billing account before relying on cost-export queries. Creating the dataset in Terraform does not configure export. The workload never writes to `gcp_billing_export_*` tables.

Google's [billing export timing documentation](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables#frequency_of_data_loads) says delivery timing varies, without a latency guarantee. Request labels commonly appear within a day, but costs can take more than 24 hours; initial export backfill can take longer. An absent billing row immediately after a successful API call is not evidence that no usage occurred. Free allowances and credits can also yield zero net cost for genuine activity.

The workload sends `run_id` in Vertex request-body labels and labels its BigQuery jobs. Google documents that [request-body labels reach billing for supported pay-as-you-go inference](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/add-labels-to-api-calls). Do not infer that GCS custom metadata or Pub/Sub message attributes automatically become billing labels. Project/resource/time/SKU correlation is needed for those services. A run-level label is not an exact per-document invoice, and request labels may be ignored for other consumption models. Per-key unique label values are limited, so this run-ID approach is intended for a small lab rather than unbounded production traffic.

Once your standard or detailed export has arrived, substitute its actual table name and supply `@project_id`, `@run_id`, `@start_utc`, and `@end_utc` parameters. The time window should cover the run's UTC interval with enough margin for provider aggregation:

```sql
SELECT
  service.description AS service,
  sku.description AS sku,
  usage.unit AS usage_unit,
  SUM(usage.amount) AS reported_usage,
  currency,
  SUM(CAST(cost AS NUMERIC)) AS cost_before_credits,
  SUM(CAST(cost AS NUMERIC) + IFNULL((
    SELECT SUM(CAST(credit.amount AS NUMERIC))
    FROM UNNEST(credits) AS credit
  ), 0)) AS net_cost,
  MAX(export_time) AS latest_export
FROM `YOUR_PROJECT.YOUR_DATASET.YOUR_BILLING_EXPORT_TABLE`
WHERE project.id = @project_id
  AND usage_start_time >= @start_utc
  AND usage_start_time < @end_utc
  AND EXISTS (
    SELECT 1 FROM UNNEST(labels) AS label
    WHERE label.key = 'run_id' AND label.value = @run_id
  )
GROUP BY service, sku, usage_unit, currency
ORDER BY service, sku, usage_unit;
```

The label-filtered query finds matching labelled services, not the entire pipeline's spend. To inspect Storage and Pub/Sub, remove that label predicate and correlate the project's resource and time-window activity separately. Keep usage grouped by unit and SKU; adding bytes, tokens, and requests into one quantity would not be meaningful. For the project's provider charges by service, use `sunstone billing download gcp` and load the result; that gives a project/service view of billed and effective cost, rather than per-run attribution.

## What this demonstrates

A successful executed run demonstrates that mock business input caused real GCP resource operations and real model inference. It records those observations without inventing token counts, durations, model outcomes, or billed costs. It does not establish business value, compare manual versus AI labor cohorts, run a RAG retrieval system, or ensure a positive invoice charge. Provider billing remains a separate evidence source reconciled after export arrives.
