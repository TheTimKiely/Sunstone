# Allocation experiments

Open **Allocation** in Workload Inspector at `http://127.0.0.1:8502/allocation`. The two main controls are **Allocation method** (**Request labels (direct)** or **Usage proportions**) and **Department** (**All departments** or an individual department). The main table and bar chart list Finance, HR, IT, Operations, Sales and Unallocated. Department names come from `src/sunstone/config/departments.json`, plus any additional identities in real provider labels or telemetry. This roster supplies names, not synthetic measurements.

Every amount is in ordinary currency, including tiny amounts such as **$0.000038**; the Allocation page never scales values to micro-USD. The table shows recorded requests, requests with charge evidence, reported cost and its reconciliation state. **Pending** is an unknown reported cost, not $0.00. A genuine $0.00 requires linked provider amount evidence. Departments with no activity show **No cost evidence**. Known department assignments with outstanding requests are labeled **partial**.

The table and charts use the same department rows. The request chart shows **With cost evidence** and **Awaiting cost evidence** counts. Dollar bars are suppressed if no department has provider-cost evidence, instead of drawing zero-cost department bars beside an unrelated unallocated total. When cost evidence exists, the dollar chart uses only known assignments and marks partial amounts. The available provider total and unallocated remainder still cover all selected services and older activity in the invoice month; they are not the measured cost of newly observed requests.

The four summary cards show reported, assigned and unallocated cost plus **Unallocated percentage**. Cards cover the full selected provider scope, even when a department filter hides other departments. Coverage is `sum(abs(unallocated line amounts)) / sum(abs(source charge amounts))`; credits cannot cancel charges and distort the percentage. Cost cards preserve signed amounts. A zero denominator is unavailable; missing amounts are explicitly excluded from known totals.

Recorded requests combine selected imported telemetry and matching local runs, deduplicated by request ID. Local data is status evidence only and is never silently added to allocation inputs. Request reconciliation validates project, interval, endpoint, mapped positive-quantity usage meters and actual label or allocation-ledger links. All required nonzero input/output meters need evidence; a department-only aggregate label does not prove that each request is matched. Missing telemetry, unsupported mappings, missing labels and partial meters retain distinct reasons. Linked meter evidence is not a guarantee of final invoice completeness or a quantity-level invoice reconciliation.

The top of the page distinguishes **latest request time**, **latest observed relevant model charge window**, and **last provider data pull**. A fresh pull can still contain older provider activity. An observed charge-window boundary does not guarantee complete charges before that time. Expand **Trace each request to provider charge evidence** for request/run IDs, imported state, required and matched SKUs, source charge IDs and the exact reason.

**Sync provider charges and telemetry** explicitly calls the existing usage sync and ingestion workflow for the selected configured project/month, with a 256 MiB total BigQuery scan cap. It downloads current export data, reads application and operational telemetry, applies migrations, bulk-ingests PostgreSQL and clears saved-view caches. It never runs a workload or model request. Failed/partial collection remains visible, including the audit report. A successful sync does not imply provider charges have arrived or allocation is complete. Page loads and **Refresh data** only reload saved evidence and never invoke cloud collection.

Currency, service scope, cost basis, alternative reporting levels and proportional policies are under **Advanced allocation settings**. The optional **Cost allocation over time** line chart uses ordinary currency too. **How the allocation methods differ** is a plain currency table, without a second bar chart. The separate five-department learning example remains optional and clearly marked synthetic.

Both methodologies run independently over the same selected provider charges. Allocated amounts plus the signed unallocated remainder reconcile to each original source charge, including credits and precision below a cent. Billed cost and effective cost are separate choices; estimates are never included. Department, workload, run and task are alternative reporting levels, not additive amounts.

## Provider labels

The selected destination must be present in the provider's `x_Labels`/FOCUS tags (`department`, `workload`, `run_id`, or `task_id`). Missing labels leave the source amount unallocated. The engine does not silently infer departments from partial telemetry or fall back to proportional allocation. The existing `document-triage` workload label maps to Sunstone's `WL-GCP-DOCUMENT-TRIAGE-01` identity.

Gemini pay-as-you-go request-body labels can reach billing; observability-only headers and object metadata are not substitutes for billing labels. Provisioned Throughput and shared resources may need a proportional policy. Existing unlabeled charges cannot be retroactively relabeled by changing internal telemetry.

## Usage proportions

The default driver is matching billable tokens. Source lines are pooled across label partitions by billing account, project, SKU, charge interval, endpoint/region, resource, category, correction class and unit. They are kept separate by currency and cost basis. Candidate telemetry must match the project, model/SKU, endpoint and half-open charge interval; replicas are deduplicated and contradictory measurements rejected.

Input and output SKUs use their own meters from `gcp_token_meters.json`: standard input subtracts recorded cached tokens, and output includes recorded thinking tokens. Unsupported variants and unrelated service meters remain unallocated. The default denominator is the provider-reported quantity, so missing usage or missing department/run/task identity retains its cost share. Overcoverage and overlapping token pools are reported as ambiguous instead of silently redistributing money.

**Normalize to the full pool** explicitly assumes observed measurements represent the entire pool. **Request count (proxy)** similarly distributes matched shared charges by observed requests, not measured storage/CPU consumption. These are useful policy experiments, not direct provider attribution. Unknown destination identities still keep an unallocated share. Normalization can change results substantially; the selected assumptions are retained in the exported report.

## Five-department example

The isolated example has three illustrative charges totaling $20 and five distinct tasks consuming 1,000 input tokens. It never enters PostgreSQL and does not execute a workload.

| Destination | Provider labels | Usage proportions |
|---|---:|---:|
| Finance | $8 | $8 |
| HR | $4 | $4 |
| Operations | $0 attributed | $3 |
| Sales | $0 attributed | $3 |
| IT | $0 attributed | $2 |
| Unallocated | $8 | $0 |

Only Finance and HR have department labels on their source charges. Telemetry identifies all five departments. Zero attributed by the label method does not establish zero actual consumption; the missing attribution is visible in the $8 remainder.

For imported data, **Experiment with department assignments** lets you assign departments to known runs in the current browser session. Overrides change the telemetry used by the proportional method, while provider labels remain unchanged. A prominent experiment warning stays visible. This does not edit imported facts, billing labels or cloud resources.

## Send department identity in future workload requests

Run the following in the repository for a plan only (no GCP operations):

```powershell
.\.venv\Scripts\python.exe -m workloads.gcp.gcp_ai_workload --documents 5 --department finance --department hr --department operations --department sales --department it
```

Repeat `--department` to assign documents round-robin, or provide one value for the whole run. Add `--execute` only when you intend to run the real workload and incur its resource usage. Department identity is retained in the actual Gemini request labels, local request snapshots, usage metadata, object metadata and Pub/Sub messages. A mixed-department run's shared BigQuery jobs are not mislabeled as belonging to one department; single-department runs can label those jobs directly.

Optional `--label-tasks` adds task IDs to individual Gemini request labels. Use it selectively for experiments: Google's request-label key cardinality limits make unbounded unique run/task billing labels unsuitable for long-lived deployments. Internal telemetry retains complete IDs regardless. The lab's department assignment is operator-supplied, not an authentication or employee-directory system.

After executing and after provider export arrives, collect the evidence as usual:

```powershell
sunstone usage sync gcp --billing-period 2026-11 --telemetry --ingest
```

Refresh the dashboard, select the appropriate source and month, and compare the methods. Older records without departments remain unidentified unless you explicitly apply session-only experimental assignments.

## Evidence and retention

Allocation is computed on demand; source financial facts and existing financial summary views are unchanged. Expand **Source charges, allocation evidence & export** to inspect or download the selected ledger as CSV and both alternatives as JSON. Exports retain method, engine version, configuration, source cost IDs, file/batch provenance, input fingerprints, weights, supporting usage IDs and the unallocated remainder. Negative unallocated amounts are valid when a credit cannot be attributed.
