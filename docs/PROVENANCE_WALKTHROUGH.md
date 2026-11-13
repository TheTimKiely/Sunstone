# Retired synthetic complaint CRM example

> **Do not import this example.** Its paired rows reuse a task ID for manual and AI-assisted executions, conflating a case/scenario with a task execution. The invented times demonstrate file lineage but do not establish a valid operational comparison. The instructions and captured output below are historical records of that provenance test.
>
> A replacement needs distinct task execution IDs, comparable baseline and AI cohorts, and per-task averages with task counts and quality checks. The current sum-of-minutes comparison also needs revision before supporting unequal cohort sizes. The original CSV is retained unchanged for file-hash verification.

## Source choice

[`ARCHITECTURE.md`, section 5](ARCHITECTURE.md#5-input-sources-and-maturation-path) identifies CRM/workflow systems as sources for operational tasks and process/task telemetry as a source for labor measurements. A complaint-management CRM is therefore a suitable operational source for `UC-COMPLAINT-TRIAGE`. The architecture does not specify a CRM vendor.

[`complaints_crm_labor.csv`](../data/sample/complaints_crm_labor.csv) is a fictional complaint CRM's activity-duration export, already mapped to Sunstone's labor CSV columns. It works with the existing labor importer. It is not a vendor-native export or a new CRM connector; native task/outcome imports remain future work.

The file contains 12 entirely synthetic time entries: manual and AI-assisted controlled replays of six complaint cases. One AI-assisted replay takes longer because of a routing correction. Case IDs, activity IDs, analyst keys, timestamps, and measurements are invented. Every record has a `SYNTHETIC` note, and `source_system=sample-complaints-crm` activates the synthetic-data warning in `explain`. `OBSERVED` describes the simulated time-entry type, not independent verification of these values.

## Import and explain

From the repository root with the virtual environment activated and `DATABASE_URL` configured:

```powershell
sunstone db init
sunstone validate data/sample/complaints_crm_labor.csv --domain labor
sunstone ingest labor data/sample/complaints_crm_labor.csv
sunstone metrics explain UC-COMPLAINT-TRIAGE
```

If the virtual environment is not activated, prefix each command with `.\.venv\Scripts\python.exe -m` (for example, `.\.venv\Scripts\python.exe -m sunstone metrics explain UC-COMPLAINT-TRIAGE`).

This adds rows to the existing complaint-triage use case. Its labor IDs and source record IDs are distinct from the original sample files. Reimporting this file updates the same 12 facts and creates a fresh batch; it does not duplicate those facts. `sunstone sample load` continues to load only the original three starter files, so import this extract explicitly.

## Follow one time entry

The AI-assisted time entry for case `CRM-SYNTH-1001` follows this chain:

1. The file contains `labor_id=LAB-CRM-SYNTH-1001-A`, `source_record_id=CRM-SYNTH-TIME-1001-A`, `task_id=TASK-CRM-SYNTH-1001`, and `minutes_spent=5`.
2. The importer reads one byte snapshot, validates it, and computes SHA-256. It records the filename, hash, ingestion timestamp, `record_count=12`, and `transformation_version=labor-csv-v1` in `sunstone.ingestion_batch`.
3. `sunstone.fact_labor` stores the transformed time entry and its `ingestion_batch_id`, together with the source system, source record ID, and attribution keys.
4. `sunstone.v_use_case_operational_summary` sums the use case's baseline and AI-assisted minutes and calculates capacity hours.
5. `metrics explain` reads the facts, joins their batches, displays their provenance, and reconciles the calculation with that view.

Under `LABOR CAPACITY`, find `LAB-CRM-SYNTH-1001-A` and `source=sample-complaints-crm/CRM-SYNTH-TIME-1001-A`. The next line identifies its source filename, full hash, batch ID/timestamp, count, and transformation version. All 12 entries from this import should reference the same batch.

You can also inspect the join directly in PostgreSQL:

```sql
SELECT f.labor_id, f.task_id, f.measurement_context, f.minutes_spent,
       f.source_system, f.source_record_id,
       b.ingestion_batch_id, b.source_filename, b.source_sha256,
       b.ingested_at, b.record_count, b.transformation_version
FROM sunstone.fact_labor f
JOIN sunstone.ingestion_batch b USING (ingestion_batch_id)
WHERE f.use_case_id = 'UC-COMPLAINT-TRIAGE'
  AND f.source_system = 'sample-complaints-crm'
ORDER BY f.labor_id;
```

Compare the displayed batch hash with the retained file:

```powershell
Get-FileHash -Algorithm SHA256 data/sample/complaints_crm_labor.csv
```

Hexadecimal letter case does not affect the comparison. Editing the file or changing its line endings changes its hash. Sunstone retains the filename and hash; keep the file itself to verify or reopen it later.

## Expected results and verified run

With only this file loaded, validation checks 12 rows and the labor calculation is:

```text
Baseline=90 min, AI-assisted=45 min, capacity_hours=0.75
```

All four operational reconciliation checks should report `[OK]`. This demonstrates file-to-batch-to-fact-to-metric lineage for labor. It does not supply AI invocation, billing, task, outcome, financial realization, or risk records. These simulated capacity hours are not realized financial savings.

`explain` aggregates every record for the use case. If the original `labor.csv` is also loaded, the expected combined totals are 109.5 baseline minutes and 56 AI-assisted minutes, or approximately 0.891667 capacity hours. Other existing records will change the totals further; use the source-system filter above to inspect this extract alone. Since this extract does not populate `fact_task`, `sunstone validate labor` may warn that its task references are missing, consistent with the current architecture.

[`examples/complaints_crm_explain.txt`](examples/complaints_crm_explain.txt) captures an actual successful run of `db init`, file validation, ingestion, and `metrics explain` in an isolated PostgreSQL database containing only this file. Verification also checked that the file hash matched the persisted batch and all 12 facts linked to that batch. The test database was removed afterward. Your batch ID and ingestion timestamp will differ; the configured Sunstone database was not changed by that verification.
