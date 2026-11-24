# Sunstone Architecture

## 1. Purpose

Sunstone is a pragmatic **AI value decision system** for a small or medium organization that needs to answer a deceptively simple question:

> Where is AI creating defensible value after accounting for total cost, actual performance, operational impact, residual risk, and financial realization—and where should the next dollar go?

Sunstone is deliberately not a FinOps dashboard, an LLM observability platform, or an AI governance system by itself. It connects evidence from those disciplines into one decision model.

The initial implementation assumes a small team, limited budget, and mixed data maturity. Manual CSVs and benchmarks are acceptable at first as long as their provenance is explicit. The architecture must support replacing those manual sources with automated feeds later without changing the core model.

## 2. Decision model

Sunstone tracks nine executive dimensions:

1. **Strategic relevance** — Is the use case important to the company's strategy or competitive position?
2. **No-action exposure** — What is the cost/risk of moving too slowly or not adopting?
3. **Total Cost of AI** — What does the capability genuinely cost across technology and labor?
4. **Performance and quality** — Does the AI perform well enough for the business task?
5. **Risk and controls** — What downside does AI introduce or eliminate, and are controls effective?
6. **Operational impact** — Does the end-to-end process improve, rather than only a local task?
7. **Financial realization** — Does operational benefit actually become P&L, cash, avoided cost, revenue, or enterprise value?
8. **Technical and organizational durability** — Can the capability be sustained, governed, and scaled?
9. **Strategic option value** — What future capability or learning does the investment create?

Evidence quality, uncertainty, ownership, and time apply across all nine dimensions.

```mermaid
flowchart TD
    S[Strategy and competitive position] --> U[AI use case]
    N[No-action exposure] --> U
    U --> C[Total cost of AI]
    U --> P[Performance and quality]
    U --> R[Risk and controls]
    U --> O[Operational impact]
    C --> V[Value realization]
    P --> V
    R --> V
    O --> V
    V --> F[Financial realization]
    D[Durability and option value] --> X[Portfolio decision]
    F --> X
    R --> X
    N --> X
    X --> Y[Scale / Change / Hold / Kill]
```

## 3. Evidence classes

Every important measure or claim should identify what kind of evidence supports it.

| Evidence class | Meaning | Example |
|---|---|---|
| `OBSERVED` | Directly measured operational evidence | 2.8 minutes of human review time |
| `FINANCIAL` | Reconciled/booked financial-system evidence | $24,000 contractor expense removed |
| `BENCHMARK` | External or internal reference value | Loaded labor rate from compensation benchmark |
| `CALCULATED` | Arithmetic derived from evidence | 420 capacity hours released |
| `MODELED` | Scenario/assumption-dependent estimate | Two future hires may be avoided |

Sunstone must never present `MODELED` value as `FINANCIAL` realization without a new piece of evidence.

## 4. End-to-end data flow

```mermaid
flowchart LR
    A[Cloud / SaaS billing] --> R[Raw landing\nCSV / JSON / Parquet]
    B[AI telemetry / OTel] --> R
    C[HR / labor measurements] --> R
    D[CRM / ERP / workflow] --> R
    E[Evals / quality] --> R
    F[Risk / controls] --> R
    G[GL / FP&A] --> R

    R --> N[Normalize and validate\nPython / FOCUS converter]
    N --> P[(PostgreSQL\nSunstone core model)]
    P --> T[SQL / dbt-style transforms]
    T --> M[Analytical marts / views]
    M --> BI[Power BI / BI layer]
    M --> PY[Python analysis\nexperiments / scenarios]

    BI --> Q[Executive decisions]
    PY --> Q
```

### Raw landing

Start with local or controlled object/file storage containing CSV, JSON, or Parquet. Do not force every source through an API on day one. A manually exported file with explicit provenance is better than an automated but opaque pipeline.

Provider billing downloads land under `data/raw/<provider>/<billing period>/`, with the provider, billing period, and UTC download time in each file name, and are never changed afterwards. Files derived from them for loading, such as the CSV prepared from AWS Parquet files, go under `data/prepared/<provider>/`.

### System of record

PostgreSQL is the authoritative analytical store because it is inexpensive, mature, multi-user, SQL-native, easy to connect to BI tools, and capable of retaining semi-structured provider metadata in `jsonb` where schemas are still evolving.

### Transformation

Initial transformations can live in SQL and Python. As the model grows, move reusable analytical transformations into dbt Core or an equivalent tested transformation layer. The SQL schema in this repository deliberately separates facts and dimensions so that migration is incremental rather than a rewrite.

### Reporting

Power BI is the expected executive reporting layer in a Microsoft-centric organization. Sunstone does not depend on Power BI; any SQL-capable BI tool can consume the analytical views.

## 5. Input sources and maturation path

| Domain | Initial source | Mature source | Target table |
|---|---|---|---|
| Cost | Provider FOCUS CSV (1.0–1.4); legacy starter sample | Provider-native FOCUS or official FOCUS Converter | `fact_cost` |
| AI usage | CSV / application logs | OpenTelemetry GenAI telemetry / gateway logs | `fact_ai_usage` |
| Tasks | Manual experiment/task records | Workflow/CRM/ERP | `fact_task` |
| Quality | Manual scoring | Evaluation harness / human QA | `fact_evaluation` |
| Labor | Time study CSV | HRIS + process/task telemetry | `fact_labor` |
| Outcomes | Manual extract | CRM/ERP/workflow DB | `fact_outcome` |
| Risk | Risk register | GRC/security/eval/control systems | `fact_risk` |
| Controls | Manual control testing | Automated control evidence | `fact_control_test` |
| Value | Analyst calculation | Governed value methodology | `fact_value_claim` |
| Financial realization | Manual finance confirmation | GL/FP&A/ERP | `fact_financial_realization` |
| Portfolio decisions | Meeting record | Portfolio governance workflow | `fact_portfolio_decision` |

## 6. Common attribution keys

The critical design problem is not storage volume. It is attribution.

Sunstone preserves these keys wherever they exist:

- `use_case_id` — stable business investment/use-case identity.
- `workload_id` — deployed AI application/workload.
- `task_id` — business task or transaction.
- `experiment_id` — pilot/test/cohort identity.
- `business_process_id` — end-to-end process/value stream.
- period/timestamps — necessary for cost, operational, and financial reconciliation.

A mature implementation should propagate these identifiers into OpenTelemetry resource/span attributes, provider tags/labels, cost-allocation metadata, and operational records wherever technically and legally appropriate.

## 7. Storage model

### Dimensions

- `dim_business_process`
- `dim_use_case`
- `dim_ai_workload`
- `ai_value_metric` — registry of what management wants to measure, even before data exists.

### Facts

- `fact_ai_usage`
- `fact_cost`
- `fact_task`
- `fact_evaluation`
- `fact_labor`
- `fact_outcome`
- `fact_risk`
- `fact_control_test`
- `fact_value_claim`
- `fact_financial_realization`
- `fact_portfolio_decision`

The first version favors readability and explicit provenance over maximum normalization.

### Ingestion provenance

`ingestion_batch` records the source filename, SHA-256 of the exact file bytes, ingestion timestamp, domain, input record count, and transformation version for each successful CSV import. The cost, AI usage, and labor facts reference their latest batch through `ingestion_batch_id`. The ingester validates and parses the same byte snapshot used for hashing, then commits the batch, dimension registrations, and fact upserts together. A failure rolls back those writes.

An import always receives a new batch ID, including an identical-file reimport. Facts retain their existing primary keys and update to the latest imported values and batch; earlier batch metadata is retained. Counts describe the entire source file rather than the subset for a use case or the number of newly inserted facts. Per-domain transformation versions are maintained in the Python ingestion module and change when a CSV mapping changes.

Migration `004_ingestion_batch.sql` adds nullable foreign keys so existing facts remain valid without inventing unknown file metadata. `sunstone metrics explain` joins batches to the contributing facts and labels missing batch provenance explicitly. Financial realization and risk records continue to use their existing source-system and source-record identifiers. Batch metadata does not archive source bytes, preserve historical fact values, or authenticate the source independently.

Provenance starts before import. The provider download commands record each retrieval and transformation as an event in an append-only JSON Lines file, `data/provenance/events.jsonl`, written only through `provenance.py`. Events from one command share a run ID and record source, destination, row count, size, SHA-256, FOCUS version, billing period, duration, and status; a transformation event lists the events it used as input (data lineage). The download metadata sidecars carry the run ID into the ingestion batch's `source_metadata`. Loading these events into PostgreSQL, and recording events for the audit queries and the loader itself, is planned.

All implemented PostgreSQL CSV ingesters share `bulk.py`: one buffered `COPY FROM STDIN` streams typed mapped rows into a temporary staging table, followed by set-based dimension registration and one fact upsert. Provider FOCUS snapshot refreshes additionally perform the existing scoped deletion. The caller owns the transaction, so batch, staging, dimensions, facts, and snapshot changes commit or roll back together. SQL statement count stays constant as record count grows. Existing field mappings, identifiers, transformation versions, and curated dimension values remain unchanged. No permanent staging schema or additional migration is required for this transport change.

## 8. FOCUS integration

FOCUS is the normalization boundary for technology cost and usage data. Sunstone should **consume FOCUS**, not create a competing billing vocabulary.

Current workflow:

1. If a provider already emits FOCUS, ingest it directly.
2. If it does not, use the FinOps Foundation's official `focus-converter` where the provider is supported.
3. Run the FinOps Foundation FOCUS Validator in CI/data-quality workflows before production ingestion.
4. Import the complete versioned Cost and Usage schema into `fact_cost`, preserving all provider extensions and source metadata. Store FOCUS supporting datasets separately.

Migration `005_focus_billing.sql` supports every column of the published FOCUS 1.4 Cost and Usage (65), Billing Period (6), Contract Commitment (30), and Invoice Detail (22) datasets, as well as earlier 1.0–1.3 schemas. Ingestion uses a bundled catalog derived from official release definitions, validates field structure/types and available nested JSON schemas, and retains the source version. This is complete schema consumption, not a claim of provider conformance: capability-dependent, accounting, completeness/delivery, and cross-dataset validation remain with the official Validator.

Provider costs retain billed/effective amounts separately, exact decimal precision, account and invoice identifiers, both billing/charge periods, service/SKU/resource/pricing/commitment details, tags, and full raw record/extension values. Metadata sidecars receive their own byte fingerprint and remain attached to the ingestion batch. The existing `provider_name` SQL column stores the source's provider identity across the FOCUS 1.3 rename.

Provider ingestion atomically refreshes a complete named source scope rather than appending repeated snapshots. Deterministic content/occurrence identities preserve legitimate identical charges. Scope refreshes serialize, replace corrections/omissions, and retain earlier batch metadata. Supplementary invoice and commitment amounts do not become additional cost facts. Sources without explicit Sunstone attribution use `UC-UNALLOCATED`; provider tags are preserved for later allocation rather than inferred as task-level attribution.

`sunstone billing download-gcp-focus` reads real Google native FOCUS billing rows into the raw landing area (`data/raw/gcp/`) with query metadata and a billed-byte cap, after a BigQuery dry run that logs the bytes the query would scan. The source currently exposes fields through FOCUS 1.2 and is imported as that version. No workload telemetry is converted into fabricated provider charges. See [Provider billing ingestion](PROVIDER_BILLING.md) for commands, snapshot ownership, conformance boundaries, and verification.

`sunstone billing download-aws-focus` downloads the AWS Data Exports FOCUS 1.2 export, which AWS delivers to S3 as Parquet files. It lands the files unchanged, skips billing periods whose S3 ETags and sizes are unchanged since the last download, and prepares one CSV per billing period for the same FOCUS importer. Preparation checks that the row count and the `BilledCost` and `EffectiveCost` totals per currency are identical before and after, and that the CSV passes the FOCUS 1.2 ingestion check. AWS charges load under the source system `aws-focus:<bucket>/<export_name>` and the snapshot key `billing-month:YYYY-MM`, so a reload replaces the month rather than adding to it.

The command boundary separates `sunstone usage sync-gcp` (provider quantities and costs) from `sunstone billing sync-gcp` (provider billing records). Operational telemetry is an explicit `--telemetry` option on the usage command only; default runs do not read application evidence or Cloud Monitoring. The optional path retrieves application request records and raw Cloud Monitoring model-serving metrics, keeping their identities and storage distinct from provider financial evidence. Both command paths refresh the same canonical provider cost snapshot, avoiding duplicate expenses.

The starter `focus_cost.csv` is deliberately only a small FOCUS-like subset for local development; it is not advertised as a fully conformant FOCUS dataset.

## 9. OpenTelemetry integration

OpenTelemetry GenAI semantic conventions should become the instrumentation boundary for model calls, agents, tool calls, latency, token usage, and evaluation context. Sunstone stores economic/decision facts; it should not become a raw trace store.

A production implementation should keep high-volume traces in an observability system and load only the fields needed for value attribution and analysis into PostgreSQL.

## 10. Core calculations

The calculation library intentionally keeps formulas simple and inspectable.

### Effective cost total

`effective_cost_total = sum(effective_cost)`

Use billed/effective cost according to the reporting question; do not silently mix them.

### Cost per successful outcome

`effective_cost_total / successful_outcomes`

Failed attempts remain in the numerator because they consumed resources.

### Capacity released

`(baseline_minutes - assisted_minutes) / 60 * task_volume`

Capacity is not cash savings.

### Capacity value

`capacity_hours * loaded_hourly_rate`

This is normally `CALCULATED` or `BENCHMARK` evidence until a finance mechanism realizes it.

### ROI

`(realized_value - effective_cost_total) / effective_cost_total`

Use realized value for actual ROI. Scenario ROI may use modeled value, but the evidence class must remain `MODELED`.

### Risk-adjusted net value

`realized_value + expected_loss_avoided - effective_cost_total - expected_incremental_loss`

Some risks are constraints rather than monetizable expected-loss terms; risk-appetite gates remain separate from this arithmetic.

## 11. Reporting layers

A mature BI report should eventually include:

1. **Executive Decision** — risk-adjusted value, evidence confidence, next decision gate.
2. **Portfolio** — allocation, no-action exposure, scale/hold/kill decisions.
3. **Economics** — TCA, unit economics, forecast, variance, ROI.
4. **Operations** — throughput, cycle time, bottlenecks, labor absorption.
5. **AI Performance** — quality, failure, intervention, evaluation trends.
6. **Risk & Controls** — residual risk, incidents, control effectiveness, authority/blast radius.
7. **Evidence** — observed vs benchmarked vs calculated vs modeled vs financially realized.

The starter SQL views provide only the first thin slice.

The Workload Inspector's **Allocation** page compares two calculated allocations of the same reported provider charges: direct provider-label attribution and usage-proportional attribution. The calculation module (`sunstone.allocation`) remains independent of Streamlit, PostgreSQL and cloud clients. It reads source cost and usage evidence without updating `fact_cost`, `fact_ai_usage` or financial totals. Each source amount reconciles to assigned destinations plus an explicit signed unallocated remainder. Department, workload, run and task are alternative reporting levels; pricing estimates are excluded. Request reconciliation separately establishes whether the required input/output charge meters actually link to a request. Missing charges remain pending; request counts never become financial amounts. The dashboard distinguishes source-pull timestamps from provider activity windows and uses the same department evidence rows for its table and charts. An explicit sync action reuses the existing bounded GCP download and bulk-ingestion workflow; page loads remain read-only. See [Allocation experiments](ALLOCATION.md) for matching rules, department instrumentation and the isolated five-department example.

## 12. Incremental implementation roadmap

### Stage 1 — One vertical slice (days)

- Define one use case and its owner.
- Load one cost source, AI usage source, and labor/time study.
- Establish `use_case_id` and `workload_id` across sources.
- Produce total cost, successful-use count, cost per success, and labor capacity.
- Show evidence classes explicitly.

### Stage 2 — Operational evidence (weeks)

- Add task/outcome data from the operational system.
- Add quality/evaluation evidence.
- Replace manual AI usage with OpenTelemetry/gateway telemetry.
- Automate FOCUS conversion/validation.
- Add data-quality tests and scheduled loads.

### Stage 3 — Finance and risk (1–3 months)

- Add risk/control evidence and risk appetite gates.
- Connect labor to actual workforce plans.
- Connect value claims to GL/FP&A evidence.
- Track realized versus modeled value separately.
- Introduce scenario ranges and confidence.

### Stage 4 — Portfolio management (3+ months)

- Add multiple use cases.
- Track no-action exposure and strategic option value.
- Add capital/resource constraints and prioritization.
- Create formal scale/change/hold/kill gates.
- Automate recurring FinOps/control workflows only after the measurement model is stable.

## 13. What Sunstone deliberately does not do yet

- It is not a raw observability datastore.
- It is not a replacement for a GRC system.
- It does not implement a proprietary FOCUS converter or validator.
- It does not claim that capacity value equals cash savings.
- It does not attempt causal attribution from simple correlation.
- It does not yet implement portfolio optimization, Monte Carlo simulation, or causal inference. Those belong in later analytical modules once real evidence exists.
