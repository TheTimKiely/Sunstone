# Sunstone

Sunstone is a small, extensible reference implementation for **AI value realization**: connecting AI cost and usage to business tasks, quality, labor, outcomes, risk, financial realization, and portfolio decisions.

The first goal is not to build an enterprise platform. It is to make one evidence chain work end to end and then grow without rewriting the model.

## What is included

- PostgreSQL schema for use cases, workloads, AI usage, cost, tasks, evaluations, labor, outcomes, risk, controls, value claims, financial realization, and portfolio decisions.
- `ai_value_metric` registry for the complete measurement model, including metrics that do not yet have data.
- Typer CLI for database initialization, ingestion, validation, FOCUS conversion, and summary metrics.
- CSV ingestion for three starter domains: FOCUS-like cost, AI usage, and labor measurements.
- Pure Python calculations for cost, cost per successful outcome, capacity released, capacity value, ROI, and risk-adjusted net value.
- Three internally consistent sample source files.
- Tests for calculations and validation.

Read [`ARCHITECTURE.md`](ARCHITECTURE.md) first.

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

Copy `.env.example` to `.env` and adjust `DATABASE_URL` if necessary.

### 3. Initialize the database

```bash
sunstone db init
```

The SQL files are idempotent and execute in filename order.

### 4. Validate the sample files before loading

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

## FOCUS conversion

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
├── ARCHITECTURE.md
├── README.md
├── pyproject.toml
├── .env.example
├── sql/
│   ├── 001_schema.sql
│   ├── 002_core_tables.sql
│   └── 003_views.sql
├── src/sunstone/
│   ├── cli.py
│   ├── config.py
│   ├── db.py
│   ├── ingestion.py
│   ├── validation.py
│   ├── metrics.py
│   └── focus.py
├── data/sample/
│   ├── ai_usage.csv
│   ├── focus_cost.csv
│   └── labor.csv
└── tests/
    ├── test_metrics.py
    └── test_validation.py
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

The initial tests do not require a live PostgreSQL instance.
