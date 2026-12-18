"""The example company in PostgreSQL: loading its assembled tables.

Sunstone models one company with five divisions. Its operations (tasks, timesheets, Jira
issues for AI work, sales deals, renewals, defects, finance) and its cloud bill are simulated a
week at a time (src/sunstone/company_simulation/, `sunstone example advance`), because a
learning project has no real business systems. The weeks are assembled into the company's
tables under data/prepared/synthetic/<time>/. Once loaded, the data is treated like any other source: every
row records its source system and the load (ingestion batch) that brought it in, and the
provenance log records how each file was made (the week, the company seed and the simulation's
version) and when it was loaded.

``load_example_company`` loads the assembled tables in one transaction, replacing rows from
earlier loads of the example company, and records one file_load event per file.

The company's cloud bill (billing_charges.csv) takes the same path as a provider bill:
``prepare_focus_bill`` reshapes it into one FOCUS 1.2 file per billing month (a transformation,
written under data/prepared/), and ``load_focus_bill`` loads each one through
provider_billing.ingest_focus, the function behind `sunstone billing load`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import DOWNLOAD_TIME_FORMAT
from .focus_dataset import focus_csv_bytes, validate_focus_data
from .provenance import (
    ProvenanceRun,
    find_events_that_wrote,
    record_file_load,
)
from .provider_billing import billing_month_snapshot_key, ingest_focus, metadata_path_for

logger = logging.getLogger(__name__)

# Recorded on every ingestion batch; bump it when the CSV-to-table mapping below changes.
TRANSFORMATION_VERSION = "example-company-csv-v1"
INGESTION_BATCH_DOMAIN = "operations"
# Names the load in provenance; the prefix ties it to provider "sunstone" (see provenance.py).
SOURCE_SYSTEM_PREFIX = "sunstone-example:"
# Source system for rows whose CSV names none: the organization, finance and reference files.
ORGANIZATION_SOURCE_SYSTEM = "HR and finance systems"
AI_USAGE_SOURCE_SYSTEM = "AI tool usage log"
# The AI model vendor in the company's data: AI_VENDOR_NAME in company_simulation/company.py.
AI_USAGE_PROVIDER = "Example AI Vendor"
CURRENCY = "USD"  # every amount in the company's files is in US dollars (columns end in _usd)
# The tasks' measurement_period value for the AI period; measurement_period rows use "ai".
GENERATOR_AI_PERIOD = "ai_period"
NOT_LOADED_HERE = ("billing_charges.csv",)  # loaded as FOCUS billing data by load_focus_bill


@dataclass(frozen=True)
class LoadedFile:
    """One CSV file loaded: where it came from, where it went, and how many rows."""

    file_name: str
    destination_table: str
    row_count: int


# Converting CSV text to typed values -------------------------------------------------------


def text_or_none(value: str) -> str | None:
    return value.strip() or None


def decimal_or_none(value: str) -> Decimal | None:
    return Decimal(value) if value.strip() else None


def integer_or_none(value: str) -> int | None:
    return int(value) if value.strip() else None


def boolean_or_none(value: str) -> bool | None:
    """The files hold booleans as True and False; an empty cell is unknown."""
    if not value.strip():
        return None
    if value not in ("True", "False"):
        raise ValueError(f"Expected True or False, got {value!r}")
    return value == "True"


def date_or_none(value: str) -> date | None:
    return date.fromisoformat(value) if value.strip() else None


def utc_timestamp_or_none(value: str) -> datetime | None:
    """The files hold times without a zone, meaning UTC, such as 2025-11-03 08:32:00."""
    if not value.strip():
        return None
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def _read_csv(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open(encoding="utf-8", newline="") as csv_file:
        return list(csv.DictReader(csv_file))


# Loading -----------------------------------------------------------------------------------

# Earlier loads' rows, removed before loading again so loading is repeatable. Facts that
# point at other facts come first. Dimensions are upserted instead, because allocation rules
# and measurement periods refer to them.
FACT_TABLES_REPLACED_ON_LOAD = (
    "fact_ai_usage",
    "fact_task",
    "fact_timesheet",
    "fact_ai_work_item",
    "fact_sales_deal",
    "fact_lead",
    "fact_customer_subscription",
    "fact_defect",
    "fact_payment_error",
    "fact_overtime_contractor_month",
    "fact_headcount_plan_month",
    "fact_ledger_month",
    "ref_agency_price",
)


def load_example_company(
    conn: Any, company_directory: Path, provenance_run: ProvenanceRun
) -> list[LoadedFile]:
    """Load the assembled example company into PostgreSQL, in one transaction.

    Rows from earlier loads of the example company are replaced, so loading twice gives the
    same result. Each file gets an ingestion batch and a file_load provenance event linked to
    the event that generated it. Commits on success; rolls back everything on any failure.
    """
    if getattr(conn, "autocommit", False) is True:
        raise ValueError("Loading the example company requires autocommit=False")
    logger.info("Loading the example company from %s into PostgreSQL.", company_directory)
    started = time.perf_counter()
    tables = {path.name: _read_csv(path) for path in sorted(company_directory.glob("*.csv"))}
    for file_name in NOT_LOADED_HERE:
        if file_name in tables:
            logger.info(
                "Skipped %s (%d rows): the cloud bill is loaded as FOCUS billing data by load_focus_bill.",
                file_name,
                len(tables.pop(file_name)),
            )

    try:
        _delete_earlier_example_rows(conn)
        loaded_files = [
            _load_file(conn, company_directory, file_name, destination_table, loader, tables)
            for file_name, destination_table, loader in FILE_LOADERS
        ]
        _replace_measurement_periods(conn, tables["tasks.csv"])
        conn.commit()
    except Exception as error:
        conn.rollback()
        logger.exception("Loading the example company failed; nothing was changed.")
        _record_failed_load(
            provenance_run, company_directory, time.perf_counter() - started, error
        )
        raise

    duration_seconds = time.perf_counter() - started
    for loaded_file in loaded_files:
        record_file_load(
            provenance_run,
            source_path=company_directory / loaded_file.file_name,
            destination_table=f"sunstone.{loaded_file.destination_table}",
            source_system=SOURCE_SYSTEM_PREFIX + loaded_file.file_name,
            snapshot_key=company_directory.name,
            dataset="example_company",
            focus_version=None,
            billing_period=None,
            row_count=loaded_file.row_count,
            duration_seconds=duration_seconds,
        )
    logger.info(
        "Loaded the example company from %s into PostgreSQL (%d files, %d rows) in %.1f seconds.",
        company_directory,
        len(loaded_files),
        sum(loaded_file.row_count for loaded_file in loaded_files),
        duration_seconds,
    )
    return loaded_files


def _record_failed_load(
    provenance_run: ProvenanceRun,
    company_directory: Path,
    duration_seconds: float,
    error: Exception,
) -> None:
    provenance_run.record_event(
        event_type="file_load",
        provider="sunstone",
        source=str(company_directory),
        destination="sunstone (example company tables)",
        status="failure",
        request_parameters={
            "SnapshotKey": company_directory.name,
            "Dataset": "example_company",
        },
        duration_seconds=duration_seconds,
        error_message=f"{type(error).__name__}: {error}",
    )


def _delete_earlier_example_rows(conn: Any) -> None:
    earlier_batches = (
        "SELECT ingestion_batch_id FROM sunstone.ingestion_batch "
        "WHERE transformation_version = %(version)s"
    )
    for table in FACT_TABLES_REPLACED_ON_LOAD:
        deleted = conn.execute(
            f"DELETE FROM sunstone.{table} WHERE ingestion_batch_id IN ({earlier_batches})",
            {"version": TRANSFORMATION_VERSION},
        ).rowcount
        logger.info(
            "Removed %d rows of earlier example company loads from sunstone.%s before reloading.",
            deleted,
            table,
        )


def _load_file(
    conn: Any,
    company_directory: Path,
    file_name: str,
    destination_table: str,
    loader: Any,
    tables: dict[str, list[dict[str, str]]],
) -> LoadedFile:
    if file_name not in tables:
        raise FileNotFoundError(f"{company_directory / file_name} is missing from the generation")
    rows = tables[file_name]
    ingestion_batch_id = _insert_ingestion_batch(conn, company_directory / file_name, len(rows))
    row_count = loader(conn, rows, ingestion_batch_id, tables)
    logger.info(
        "Loaded %s from %s to PostgreSQL table sunstone.%s (%d rows).",
        file_name,
        company_directory,
        destination_table,
        row_count,
    )
    return LoadedFile(file_name, destination_table, row_count)


def _insert_ingestion_batch(conn: Any, csv_path: Path, row_count: int) -> uuid.UUID:
    ingestion_batch_id = uuid.uuid4()
    conn.execute(
        """
        INSERT INTO sunstone.ingestion_batch (
            ingestion_batch_id, domain, source_filename, source_sha256, record_count,
            transformation_version
        ) VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            ingestion_batch_id,
            INGESTION_BATCH_DOMAIN,
            str(csv_path),
            hashlib.sha256(csv_path.read_bytes()).hexdigest(),
            row_count,
            TRANSFORMATION_VERSION,
        ),
    )
    return ingestion_batch_id


def _insert_rows(conn: Any, sql: str, records: list[dict[str, Any]]) -> int:
    with conn.cursor() as cursor:
        cursor.executemany(sql, records)
    return len(records)


# One loader per file. Each maps the CSV's columns to the table's, renaming where the
# generator's name differs (employee_id is a person_id; amounts drop their _usd suffix and
# carry a currency column instead).


def load_divisions(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "division_id": row["division_id"],
            "division_name": row["division_name"],
            "work_system": text_or_none(row["work_system"]),
            "primary_value_type": text_or_none(row["primary_value_type"]),
            "display_order": position,
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for position, row in enumerate(rows, 1)
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.dim_division (
            division_id, division_name, work_system, primary_value_type, display_order,
            source_system, ingestion_batch_id
        ) VALUES (
            %(division_id)s, %(division_name)s, %(work_system)s, %(primary_value_type)s,
            %(display_order)s, %(source_system)s, %(ingestion_batch_id)s
        )
        ON CONFLICT (division_id) DO UPDATE SET
            division_name = EXCLUDED.division_name,
            work_system = EXCLUDED.work_system,
            primary_value_type = EXCLUDED.primary_value_type,
            display_order = EXCLUDED.display_order,
            source_system = EXCLUDED.source_system,
            ingestion_batch_id = EXCLUDED.ingestion_batch_id
        """,
        records,
    )


def load_projects(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            **row,
            "display_order": position,
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for position, row in enumerate(rows, 1)
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.dim_project (
            project_id, project_name, division_id, display_order, source_system,
            ingestion_batch_id
        ) VALUES (
            %(project_id)s, %(project_name)s, %(division_id)s, %(display_order)s,
            %(source_system)s, %(ingestion_batch_id)s
        )
        ON CONFLICT (project_id) DO UPDATE SET
            project_name = EXCLUDED.project_name,
            division_id = EXCLUDED.division_id,
            display_order = EXCLUDED.display_order,
            source_system = EXCLUDED.source_system,
            ingestion_batch_id = EXCLUDED.ingestion_batch_id
        """,
        records,
    )


def load_people(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "person_id": row["employee_id"],
            "person_name": row["employee_name"],
            "division_id": row["division_id"],
            "job_title": text_or_none(row["job_title"]),
            "loaded_hourly_rate": Decimal(row["loaded_hourly_rate_usd"]),
            "currency": CURRENCY,
            "ai_seat_start_date": date_or_none(row["ai_seat_start_date"]),
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.dim_person (
            person_id, person_name, division_id, job_title, loaded_hourly_rate, currency,
            ai_seat_start_date, source_system, ingestion_batch_id
        ) VALUES (
            %(person_id)s, %(person_name)s, %(division_id)s, %(job_title)s,
            %(loaded_hourly_rate)s, %(currency)s, %(ai_seat_start_date)s, %(source_system)s,
            %(ingestion_batch_id)s
        )
        ON CONFLICT (person_id) DO UPDATE SET
            person_name = EXCLUDED.person_name,
            division_id = EXCLUDED.division_id,
            job_title = EXCLUDED.job_title,
            loaded_hourly_rate = EXCLUDED.loaded_hourly_rate,
            currency = EXCLUDED.currency,
            ai_seat_start_date = EXCLUDED.ai_seat_start_date,
            source_system = EXCLUDED.source_system,
            ingestion_batch_id = EXCLUDED.ingestion_batch_id
        """,
        records,
    )


def workload_id_for(use_case_id: str) -> str:
    """Each use case's AI tool is recorded as one AI workload, as fact_ai_usage requires one."""
    return f"WL-{use_case_id}"


def load_use_cases(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    """Upsert use cases and one AI workload each. dim_use_case has no ingestion batch column."""
    records = _upsert_use_cases(conn, rows)
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.dim_ai_workload (workload_id, use_case_id, name, provider)
        VALUES (%(workload_id)s, %(use_case_id)s, %(ai_tool)s, %(provider)s)
        ON CONFLICT (workload_id) DO UPDATE SET
            use_case_id = EXCLUDED.use_case_id,
            name = EXCLUDED.name,
            provider = EXCLUDED.provider,
            updated_at = now()
        """,
        records,
    )


def load_use_cases_without_workloads(
    conn: Any, rows: list[dict[str, str]], _batch_id: uuid.UUID, _: Any
) -> int:
    """Upsert use cases alone: their AI workloads are the example company's AI vendor, which a
    company with real bills does not use."""
    return len(_upsert_use_cases(conn, rows))


def _upsert_use_cases(conn: Any, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Upsert use_cases.csv's rows into dim_use_case; returns the records, with the workload
    each use case's AI tool becomes."""
    records = [
        {
            "use_case_id": row["use_case_id"],
            "name": row["name"],
            "division_id": row["division"],
            "project_id": row["project"],
            "ai_tool": row["ai_tool"],
            "value_unit": row["value_unit"],
            "other_savings": row["other_savings"],
            "outcome_metric": text_or_none(row["outcome_metric"]),
            # Empty when only the teams are loaded (load_example_teams): the rate belongs to
            # one seed's simulation.
            "realization_rate": decimal_or_none(row["realization_rate"]),
            # Where the outcome's margin comes from, kept for the value calculations.
            "metadata": json.dumps(
                {
                    "outcome_margin_source": text_or_none(row["outcome_margin_source"]),
                    "outcome_credit_group": text_or_none(row["outcome_credit_group"]),
                }
            ),
            "workload_id": workload_id_for(row["use_case_id"]),
            "provider": AI_USAGE_PROVIDER,
            "display_order": position,
        }
        for position, row in enumerate(rows, 1)
    ]
    _insert_rows(
        conn,
        """
        INSERT INTO sunstone.dim_use_case (
            use_case_id, name, division_id, project_id, ai_tool, value_unit,
            other_savings, outcome_metric, realization_rate, metadata, display_order
        ) VALUES (
            %(use_case_id)s, %(name)s, %(division_id)s, %(project_id)s, %(ai_tool)s,
            %(value_unit)s, %(other_savings)s, %(outcome_metric)s, %(realization_rate)s,
            %(metadata)s, %(display_order)s
        )
        ON CONFLICT (use_case_id) DO UPDATE SET
            name = EXCLUDED.name,
            division_id = EXCLUDED.division_id,
            project_id = EXCLUDED.project_id,
            ai_tool = EXCLUDED.ai_tool,
            value_unit = EXCLUDED.value_unit,
            other_savings = EXCLUDED.other_savings,
            outcome_metric = EXCLUDED.outcome_metric,
            -- A teams-only load has no rate; it never erases one a company load set.
            realization_rate = COALESCE(
                EXCLUDED.realization_rate, sunstone.dim_use_case.realization_rate
            ),
            display_order = EXCLUDED.display_order,
            -- Merge, so keys other loads put in metadata are kept.
            metadata = sunstone.dim_use_case.metadata || EXCLUDED.metadata,
            updated_at = now()
        """,
        records,
    )
    return records


def load_agency_prices(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "asset_type": row["asset_type"],
            "agency_price": Decimal(row["agency_price_usd"]),
            "currency": CURRENCY,
            "price_basis": text_or_none(row["price_basis"]),
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.ref_agency_price (
            asset_type, agency_price, currency, price_basis, source_system, ingestion_batch_id
        ) VALUES (
            %(asset_type)s, %(agency_price)s, %(currency)s, %(price_basis)s, %(source_system)s,
            %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_timesheets(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "timesheet_entry_id": row["timesheet_entry_id"],
            "person_id": row["employee_id"],
            "project_id": row["project_id"],
            "week_start_date": date.fromisoformat(row["week_start_date"]),
            "hours_worked": Decimal(row["hours_worked"]),
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_timesheet (
            timesheet_entry_id, person_id, project_id, week_start_date, hours_worked,
            source_system, ingestion_batch_id
        ) VALUES (
            %(timesheet_entry_id)s, %(person_id)s, %(project_id)s, %(week_start_date)s,
            %(hours_worked)s, %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_ai_work_items(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    """The engineers' Jira issues for building and looking after the AI use cases."""
    records = [
        {
            "work_item_id": row["work_item_id"],
            "source_system": row["source_system"],
            "source_record_id": row["source_record_id"],
            "division_id": row["division_id"],
            "project_id": row["project_id"],
            "person_id": row["employee_id"],
            "use_case_id": row["use_case_id"],
            "work_type": row["work_type"],
            "week_start_date": date.fromisoformat(row["week_start_date"]),
            "hours_worked": Decimal(row["hours_worked"]),
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_ai_work_item (
            work_item_id, source_system, source_record_id, division_id, project_id, person_id,
            use_case_id, work_type, week_start_date, hours_worked, ingestion_batch_id
        ) VALUES (
            %(work_item_id)s, %(source_system)s, %(source_record_id)s, %(division_id)s,
            %(project_id)s, %(person_id)s, %(use_case_id)s, %(work_type)s, %(week_start_date)s,
            %(hours_worked)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_tasks(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "task_id": row["task_id"],
            "use_case_id": row["use_case_id"],
            "task_type": row["task_type"],
            "started_at": utc_timestamp_or_none(row["created_at"]),
            "completed_at": utc_timestamp_or_none(row["completed_at"]),
            "source_system": row["source_system"],
            "source_record_id": row["source_record_id"],
            "division_id": row["division_id"],
            "project_id": text_or_none(row["project_id"]),
            "person_id": text_or_none(row["employee_id"]),
            "complexity": text_or_none(row["complexity"]),
            "hands_on_hours": decimal_or_none(row["hands_on_hours"]),
            "needed_rework": boolean_or_none(row["needed_rework"]),
            "quality_score": decimal_or_none(row["quality_score"]),
            "quality_status": text_or_none(row["quality_status"]),
            "measurement_period": text_or_none(row["measurement_period"]),
            "assignment_group": text_or_none(row["assignment_group"]),
            "ai_was_used": boolean_or_none(row["ai_was_used"]),
            "ai_request_count": integer_or_none(row["ai_request_count"]),
            "customer_id": text_or_none(row["customer_id"]),
            "deal_id": text_or_none(row["deal_id"]),
            "lead_id": text_or_none(row["lead_id"]),
            "rework_of_task_id": text_or_none(row["rework_of_task_id"]),
            "shipped_at": utc_timestamp_or_none(row["shipped_at"]),
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_task (
            task_id, use_case_id, task_type, started_at, completed_at, source_system,
            source_record_id, division_id, project_id, person_id, complexity, hands_on_hours,
            needed_rework, quality_score, quality_status, measurement_period, assignment_group,
            ai_was_used, ai_request_count, customer_id, deal_id, lead_id, rework_of_task_id,
            shipped_at, ingestion_batch_id
        ) VALUES (
            %(task_id)s, %(use_case_id)s, %(task_type)s, %(started_at)s, %(completed_at)s,
            %(source_system)s, %(source_record_id)s, %(division_id)s, %(project_id)s,
            %(person_id)s, %(complexity)s, %(hands_on_hours)s, %(needed_rework)s,
            %(quality_score)s, %(quality_status)s, %(measurement_period)s,
            %(assignment_group)s, %(ai_was_used)s, %(ai_request_count)s, %(customer_id)s,
            %(deal_id)s, %(lead_id)s, %(rework_of_task_id)s, %(shipped_at)s,
            %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_ai_usage(
    conn: Any,
    rows: list[dict[str, str]],
    batch_id: uuid.UUID,
    tables: dict[str, list[dict[str, str]]],
) -> int:
    """AI usage events carry no use case; each takes its task's use case."""
    use_case_by_task = {task["task_id"]: task["use_case_id"] for task in tables["tasks.csv"]}
    records = [
        {
            "usage_id": row["usage_event_id"],
            "use_case_id": use_case_by_task[row["task_id"]],
            "workload_id": workload_id_for(use_case_by_task[row["task_id"]]),
            "task_id": row["task_id"],
            "occurred_at": utc_timestamp_or_none(row["event_timestamp"]),
            "provider": AI_USAGE_PROVIDER,
            "model_id": row["model_name"],
            "operation_name": row["ai_tool_name"],
            "input_tokens": integer_or_none(row["input_tokens"]),
            "output_tokens": integer_or_none(row["output_tokens"]),
            "successful": True,  # the generator records only completed requests
            "source_system": AI_USAGE_SOURCE_SYSTEM,
            "source_record_id": row["usage_event_id"],
            "person_id": text_or_none(row["employee_id"]),
            "usage_cost": decimal_or_none(row["usage_cost_usd"]),
            "currency": CURRENCY,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_ai_usage (
            usage_id, use_case_id, workload_id, task_id, occurred_at, provider, model_id,
            operation_name, input_tokens, output_tokens, successful, source_system,
            source_record_id, person_id, usage_cost, currency, ingestion_batch_id
        ) VALUES (
            %(usage_id)s, %(use_case_id)s, %(workload_id)s, %(task_id)s, %(occurred_at)s,
            %(provider)s, %(model_id)s, %(operation_name)s, %(input_tokens)s,
            %(output_tokens)s, %(successful)s, %(source_system)s, %(source_record_id)s,
            %(person_id)s, %(usage_cost)s, %(currency)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_sales_deals(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "deal_id": row["deal_id"],
            "customer_id": text_or_none(row["customer_id"]),
            "lead_id": text_or_none(row["lead_id"]),
            "person_id": text_or_none(row["employee_id"]),
            "project_id": text_or_none(row["project_id"]),
            "created_date": date.fromisoformat(row["created_date"]),
            "close_date": date_or_none(row["close_date"]),
            "deal_outcome": row["deal_outcome"],
            "list_price": decimal_or_none(row["list_price_usd"]),
            "discount_percent": decimal_or_none(row["discount_percent"]),
            "deal_amount": decimal_or_none(row["deal_amount_usd"]),
            "cost_to_deliver": decimal_or_none(row["cost_to_deliver_usd"]),
            "deal_margin": decimal_or_none(row["deal_margin_usd"]),
            "currency": CURRENCY,
            "measurement_period": text_or_none(row["measurement_period"]),
            "assignment_group": text_or_none(row["assignment_group"]),
            "lead_qualification_assignment_group": text_or_none(
                row["lead_qualification_assignment_group"]
            ),
            "proposal_and_quote_assignment_group": text_or_none(
                row["proposal_and_quote_assignment_group"]
            ),
            "follow_up_assignment_group": text_or_none(row["follow_up_assignment_group"]),
            "source_system": "Salesforce",  # where the company tracks sales (divisions.csv)
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_sales_deal (
            deal_id, customer_id, lead_id, person_id, project_id, created_date, close_date,
            deal_outcome, list_price, discount_percent, deal_amount, cost_to_deliver,
            deal_margin, currency, measurement_period, assignment_group,
            lead_qualification_assignment_group, proposal_and_quote_assignment_group,
            follow_up_assignment_group, source_system, ingestion_batch_id
        ) VALUES (
            %(deal_id)s, %(customer_id)s, %(lead_id)s, %(person_id)s, %(project_id)s,
            %(created_date)s, %(close_date)s, %(deal_outcome)s, %(list_price)s,
            %(discount_percent)s, %(deal_amount)s, %(cost_to_deliver)s, %(deal_margin)s,
            %(currency)s, %(measurement_period)s, %(assignment_group)s,
            %(lead_qualification_assignment_group)s, %(proposal_and_quote_assignment_group)s,
            %(follow_up_assignment_group)s, %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_leads(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "lead_id": row["lead_id"],
            "created_at": utc_timestamp_or_none(row["created_at"]),
            "qualification_task_id": text_or_none(row["qualification_task_id"]),
            "was_qualified": boolean_or_none(row["was_qualified"]),
            "deal_id": text_or_none(row["deal_id"]),
            "lead_qualification_assignment_group": text_or_none(
                row["lead_qualification_assignment_group"]
            ),
            "measurement_period": text_or_none(row["measurement_period"]),
            "source_system": "Salesforce",
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_lead (
            lead_id, created_at, qualification_task_id, was_qualified, deal_id,
            lead_qualification_assignment_group, measurement_period, source_system,
            ingestion_batch_id
        ) VALUES (
            %(lead_id)s, %(created_at)s, %(qualification_task_id)s, %(was_qualified)s,
            %(deal_id)s, %(lead_qualification_assignment_group)s, %(measurement_period)s,
            %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_customer_subscriptions(
    conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any
) -> int:
    records = [
        {
            "customer_id": row["customer_id"],
            "subscription_start_date": date.fromisoformat(row["subscription_start_date"]),
            "monthly_recurring_revenue": decimal_or_none(row["monthly_recurring_revenue_usd"]),
            "renewal_date": date_or_none(row["renewal_date"]),
            "renewal_outcome": text_or_none(row["renewal_outcome"]),
            "cancellation_date": date_or_none(row["cancellation_date"]),
            "cancellation_reason": text_or_none(row["cancellation_reason"]),
            "assignment_group": text_or_none(row["assignment_group"]),
            "annual_margin": decimal_or_none(row["annual_margin_usd"]),
            "currency": CURRENCY,
            "source_system": "Zendesk",  # where Customer Support tracks customers (divisions.csv)
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_customer_subscription (
            customer_id, subscription_start_date, monthly_recurring_revenue, renewal_date,
            renewal_outcome, cancellation_date, cancellation_reason, assignment_group,
            annual_margin, currency, source_system, ingestion_batch_id
        ) VALUES (
            %(customer_id)s, %(subscription_start_date)s, %(monthly_recurring_revenue)s,
            %(renewal_date)s, %(renewal_outcome)s, %(cancellation_date)s,
            %(cancellation_reason)s, %(assignment_group)s, %(annual_margin)s, %(currency)s,
            %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_defects(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "defect_id": row["defect_id"],
            "code_review_task_id": text_or_none(row["code_review_task_id"]),
            "was_caught_in_review": boolean_or_none(row["was_caught_in_review"]),
            "rework_hours_if_not_caught": decimal_or_none(row["rework_hours_if_not_caught"]),
            "found_at": utc_timestamp_or_none(row["found_at"]),
            "source_system": "Jira",  # where Engineering tracks work (divisions.csv)
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_defect (
            defect_id, code_review_task_id, was_caught_in_review, rework_hours_if_not_caught,
            found_at, source_system, ingestion_batch_id
        ) VALUES (
            %(defect_id)s, %(code_review_task_id)s, %(was_caught_in_review)s,
            %(rework_hours_if_not_caught)s, %(found_at)s, %(source_system)s,
            %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_payment_errors(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "payment_error_id": row["payment_error_id"],
            "task_id": text_or_none(row["task_id"]),
            "error_amount": decimal_or_none(row["error_amount_usd"]),
            "currency": CURRENCY,
            "was_caught": boolean_or_none(row["was_caught"]),
            "found_at": utc_timestamp_or_none(row["found_at"]),
            "source_system": "Jira",  # where Finance Operations tracks work (divisions.csv)
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_payment_error (
            payment_error_id, task_id, error_amount, currency, was_caught, found_at,
            source_system, ingestion_batch_id
        ) VALUES (
            %(payment_error_id)s, %(task_id)s, %(error_amount)s, %(currency)s, %(was_caught)s,
            %(found_at)s, %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_overtime_and_contractor_spend(
    conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any
) -> int:
    records = [
        {
            "month_start_date": date.fromisoformat(row["month_start_date"]),
            "division_id": row["division_id"],
            "overtime_hours": decimal_or_none(row["overtime_hours"]),
            "overtime_cost": decimal_or_none(row["overtime_cost_usd"]),
            "contractor_hours": decimal_or_none(row["contractor_hours"]),
            "contractor_cost": decimal_or_none(row["contractor_cost_usd"]),
            "currency": CURRENCY,
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_overtime_contractor_month (
            month_start_date, division_id, overtime_hours, overtime_cost, contractor_hours,
            contractor_cost, currency, source_system, ingestion_batch_id
        ) VALUES (
            %(month_start_date)s, %(division_id)s, %(overtime_hours)s, %(overtime_cost)s,
            %(contractor_hours)s, %(contractor_cost)s, %(currency)s, %(source_system)s,
            %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_headcount_plan(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "month_start_date": date.fromisoformat(row["month_start_date"]),
            "division_id": row["division_id"],
            "planned_headcount": integer_or_none(row["planned_headcount"]),
            "actual_headcount": integer_or_none(row["actual_headcount"]),
            "planned_hire_annual_cost": decimal_or_none(row["planned_hire_annual_cost_usd"]),
            "currency": CURRENCY,
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_headcount_plan_month (
            month_start_date, division_id, planned_headcount, actual_headcount,
            planned_hire_annual_cost, currency, source_system, ingestion_batch_id
        ) VALUES (
            %(month_start_date)s, %(division_id)s, %(planned_headcount)s,
            %(actual_headcount)s, %(planned_hire_annual_cost)s, %(currency)s,
            %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


def load_ledger(conn: Any, rows: list[dict[str, str]], batch_id: uuid.UUID, _: Any) -> int:
    records = [
        {
            "month_start_date": date.fromisoformat(row["month_start_date"]),
            "division_id": row["division_id"],
            "account_category": row["account_category"],
            "actual_amount": decimal_or_none(row["actual_amount_usd"]),
            "budget_amount": decimal_or_none(row["budget_amount_usd"]),
            "currency": CURRENCY,
            "source_system": ORGANIZATION_SOURCE_SYSTEM,
            "ingestion_batch_id": batch_id,
        }
        for row in rows
    ]
    return _insert_rows(
        conn,
        """
        INSERT INTO sunstone.fact_ledger_month (
            month_start_date, division_id, account_category, actual_amount, budget_amount,
            currency, source_system, ingestion_batch_id
        ) VALUES (
            %(month_start_date)s, %(division_id)s, %(account_category)s, %(actual_amount)s,
            %(budget_amount)s, %(currency)s, %(source_system)s, %(ingestion_batch_id)s
        )
        """,
        records,
    )


# (file, destination table, loader), in an order that satisfies the foreign keys:
# the organization first, then tasks before the AI usage that points at them.
FILE_LOADERS = (
    ("divisions.csv", "dim_division", load_divisions),
    ("projects.csv", "dim_project", load_projects),
    ("employees.csv", "dim_person", load_people),
    ("use_cases.csv", "dim_use_case", load_use_cases),
    ("content_agency_prices.csv", "ref_agency_price", load_agency_prices),
    ("timesheet_entries.csv", "fact_timesheet", load_timesheets),
    ("ai_work_items.csv", "fact_ai_work_item", load_ai_work_items),
    ("tasks.csv", "fact_task", load_tasks),
    ("ai_usage_events.csv", "fact_ai_usage", load_ai_usage),
    ("sales_deals.csv", "fact_sales_deal", load_sales_deals),
    ("leads.csv", "fact_lead", load_leads),
    ("customer_subscriptions.csv", "fact_customer_subscription", load_customer_subscriptions),
    ("defects.csv", "fact_defect", load_defects),
    ("payment_errors.csv", "fact_payment_error", load_payment_errors),
    (
        "overtime_and_contractor_spend.csv",
        "fact_overtime_contractor_month",
        load_overtime_and_contractor_spend,
    ),
    ("headcount_plan.csv", "fact_headcount_plan_month", load_headcount_plan),
    ("ledger_monthly.csv", "fact_ledger_month", load_ledger),
)


# The teams alone --------------------------------------------------------------------------

# Where `sunstone example load-teams` writes the teams, under data/prepared/.
EXAMPLE_TEAMS_FOLDER = "example_teams"
TEAM_FILE_LOADERS = (
    ("divisions.csv", "dim_division", load_divisions),
    ("projects.csv", "dim_project", load_projects),
    ("use_cases.csv", "dim_use_case", load_use_cases_without_workloads),
)


def write_example_teams(prepared_data_dir: Path, provenance_run: ProvenanceRun) -> Path:
    """Write the example company's divisions, projects and use cases, as the simulation's code
    defines them, to data/prepared/example_teams/<UTC time>/. Returns the folder.

    The same three files `sunstone example advance` assembles, except that use cases have no
    realization rate: that comes from one seed's simulation, not from the teams.
    """
    import pandas as pd

    from .company_simulation.company import AI_ENABLEMENT_PROJECTS, DIVISIONS, PROJECTS
    from .company_simulation.files import as_text_table, write_table
    from .company_simulation.use_cases import use_cases_table

    use_cases = use_cases_table()
    use_cases["realization_rate"] = None
    tables = {
        "divisions.csv": pd.DataFrame(DIVISIONS),
        "projects.csv": pd.DataFrame([*PROJECTS, *AI_ENABLEMENT_PROJECTS]),
        "use_cases.csv": use_cases,
    }
    directory = (
        prepared_data_dir / EXAMPLE_TEAMS_FOLDER / datetime.now(UTC).strftime(DOWNLOAD_TIME_FORMAT)
    )
    for file_name, table in tables.items():
        path = directory / file_name
        write_table(as_text_table(table), path)
        provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source="the example company's teams, in sunstone.company_simulation",
            destination=str(path),
            status="success",
            request_parameters={"Transformation": "the example company's teams alone"},
            row_count=len(table),
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        logger.info("Wrote %s (%d rows) to %s.", file_name, len(table), path)
    return directory


def load_example_teams(
    conn: Any, teams_directory: Path, provenance_run: ProvenanceRun
) -> list[LoadedFile]:
    """Load write_example_teams' files into dim_division, dim_project and dim_use_case, in one
    transaction. Upserts, so loading again changes nothing; no other table is touched."""
    if getattr(conn, "autocommit", False) is True:
        raise ValueError("Loading the example teams requires autocommit=False")
    started = time.perf_counter()
    tables = {
        file_name: _read_csv(teams_directory / file_name) for file_name, _, _ in TEAM_FILE_LOADERS
    }
    try:
        loaded_files = [
            _load_file(conn, teams_directory, file_name, destination_table, loader, tables)
            for file_name, destination_table, loader in TEAM_FILE_LOADERS
        ]
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Loading the example teams failed; nothing was changed.")
        raise
    duration_seconds = time.perf_counter() - started
    for loaded_file in loaded_files:
        record_file_load(
            provenance_run,
            source_path=teams_directory / loaded_file.file_name,
            destination_table=f"sunstone.{loaded_file.destination_table}",
            source_system=SOURCE_SYSTEM_PREFIX + loaded_file.file_name,
            snapshot_key=teams_directory.name,
            dataset="example_teams",
            focus_version=None,
            billing_period=None,
            row_count=loaded_file.row_count,
            duration_seconds=duration_seconds,
        )
    return loaded_files


# Measurement periods -----------------------------------------------------------------------

MEASUREMENT_PERIOD_SOURCE_SYSTEM = SOURCE_SYSTEM_PREFIX + "tasks.csv"


def measurement_periods_from_tasks(task_rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Each division's baseline and AI period: the months its tasks were created in.

    A period runs from the first day of its first month up to, not including, the first day
    of the month after its last task, like a FOCUS billing period. Only original tasks count:
    a rework keeps its original's period but can be done after that period has ended.
    """
    months: dict[tuple[str, str], list[date]] = {}
    for task in task_rows:
        if task.get("rework_of_task_id"):
            continue
        created = utc_timestamp_or_none(task["created_at"])
        if created is None:
            raise ValueError(f"Task {task['task_id']} in tasks.csv has no created_at")
        key = (task["division_id"], task["measurement_period"])
        months.setdefault(key, []).append(created.date().replace(day=1))
    periods = []
    for (division_id, generator_period), division_months in sorted(months.items()):
        period_type = "ai" if generator_period == GENERATOR_AI_PERIOD else generator_period
        last_month = max(division_months)
        periods.append(
            {
                "measurement_period_id": f"{division_id}:{period_type}",
                "period_type": period_type,
                "division_id": division_id,
                "period_start": min(division_months),
                "period_end": _first_day_of_next_month(last_month),
                "source_system": MEASUREMENT_PERIOD_SOURCE_SYSTEM,
            }
        )
    return periods


def _first_day_of_next_month(month_start: date) -> date:
    if month_start.month == 12:
        return date(month_start.year + 1, 1, 1)
    return date(month_start.year, month_start.month + 1, 1)


def _replace_measurement_periods(conn: Any, task_rows: list[dict[str, str]]) -> None:
    periods = measurement_periods_from_tasks(task_rows)
    conn.execute(
        "DELETE FROM sunstone.measurement_period WHERE source_system = %s",
        (MEASUREMENT_PERIOD_SOURCE_SYSTEM,),
    )
    _insert_rows(
        conn,
        """
        INSERT INTO sunstone.measurement_period (
            measurement_period_id, period_type, division_id, period_start, period_end,
            source_system
        ) VALUES (
            %(measurement_period_id)s, %(period_type)s, %(division_id)s, %(period_start)s,
            %(period_end)s, %(source_system)s
        )
        """,
        periods,
    )
    logger.info(
        "Derived %d measurement periods (baseline and AI, per division) from tasks.csv into "
        "sunstone.measurement_period.",
        len(periods),
    )


# The cloud bill as FOCUS ------------------------------------------------------------------

BILL_FILE_NAME = "billing_charges.csv"
FOCUS_VERSION = "1.2"
# The source system every month of the company's generated bill is loaded under; its prefix
# makes the provenance provider "sunstone".
BILL_SOURCE_SYSTEM = SOURCE_SYSTEM_PREFIX + "billing"
# The FOCUS 1.2 columns written, in order. The generator's own columns keep their names, except
# ServiceProviderName, which is FOCUS 1.3's name for 1.2's ProviderName.
FOCUS_BILL_COLUMNS = (
    "BillingAccountId",
    "BillingAccountName",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ChargeCategory",
    "ChargeClass",
    "ChargeDescription",
    "ChargeFrequency",
    "ProviderName",
    "PublisherName",
    "InvoiceIssuerName",
    "ServiceCategory",
    "ServiceName",
    "BilledCost",
    "EffectiveCost",
    "ListCost",
    "ContractedCost",
    "ConsumedQuantity",
    "ConsumedUnit",
    "PricingQuantity",
    "PricingUnit",
    "Tags",
)
# ChargeFrequency in FOCUS: a Purchase in this bill is a monthly AI assistant seat fee, which
# recurs; every Usage charge is metered.
CHARGE_FREQUENCY_BY_CHARGE_CATEGORY = {"Purchase": "Recurring", "Usage": "Usage-Based"}


def billing_account_id_for(provider_name: str) -> str:
    """The company's one billing account with a provider, such as aws-billing-account."""
    return provider_name.lower().replace(" ", "-") + "-billing-account"


def focus_charge_from_generated_charge(charge: dict[str, str]) -> dict[str, str]:
    """One generated charge as a FOCUS 1.2 row. Values are kept as the generator wrote them.

    The generator prices everything at public on-demand rates with no discounts, credits or
    commitments, so list cost (public price), contracted cost (after negotiated discounts),
    effective cost (after commitments) and billed cost (the invoice) are the same amount.
    """
    billing_period_start = datetime.fromisoformat(charge["BillingPeriodStart"])
    billing_period_end = _first_day_of_next_month(billing_period_start.date())
    provider_name = charge["ServiceProviderName"]
    return {
        "BillingAccountId": billing_account_id_for(provider_name),
        "BillingAccountName": "",
        "BillingCurrency": charge["BillingCurrency"],
        "BillingPeriodStart": charge["BillingPeriodStart"],
        "BillingPeriodEnd": f"{billing_period_end.isoformat()}T00:00:00Z",
        "ChargePeriodStart": charge["ChargePeriodStart"],
        "ChargePeriodEnd": charge["ChargePeriodEnd"],
        "ChargeCategory": charge["ChargeCategory"],
        "ChargeClass": "",  # empty: no charge in the generated bill corrects an earlier one
        "ChargeDescription": charge["ChargeDescription"],
        "ChargeFrequency": CHARGE_FREQUENCY_BY_CHARGE_CATEGORY[charge["ChargeCategory"]],
        "ProviderName": provider_name,
        "PublisherName": provider_name,  # each provider sells only its own services here
        "InvoiceIssuerName": provider_name,  # bought directly, not through a reseller
        "ServiceCategory": charge["ServiceCategory"],
        "ServiceName": charge["ServiceName"],
        "BilledCost": charge["BilledCost"],
        "EffectiveCost": charge["EffectiveCost"],
        "ListCost": charge["BilledCost"],
        "ContractedCost": charge["BilledCost"],
        "ConsumedQuantity": charge["ConsumedQuantity"],
        "ConsumedUnit": charge["ConsumedUnit"],
        # The generator prices per unit consumed, so the priced quantity is the consumed one.
        "PricingQuantity": charge["ConsumedQuantity"],
        "PricingUnit": charge["ConsumedUnit"],
        "Tags": charge["Tags"],
    }


def prepare_focus_bill(
    company_directory: Path, prepared_data_directory: Path, provenance_run: ProvenanceRun
) -> list[Path]:
    """Write the generated bill as one FOCUS 1.2 file per billing month, with metadata files.

    The raw billing_charges.csv is left unchanged; the FOCUS files go to
    data/prepared/synthetic/<generation time>/. Each is checked against the FOCUS 1.2
    specification before it is written, and recorded as a transformation event whose input
    is the event that generated billing_charges.csv.
    """
    bill_path = company_directory / BILL_FILE_NAME
    charges = _read_csv(bill_path)
    output_directory = prepared_data_directory / "synthetic" / company_directory.name
    output_directory.mkdir(parents=True, exist_ok=True)
    bill_sha256 = hashlib.sha256(bill_path.read_bytes()).hexdigest()
    generation_event_ids = find_events_that_wrote(
        provenance_run.events_path, bill_path, bill_sha256
    )
    logger.info(
        "Preparing FOCUS %s files from %s to %s (%d charges, billed cost %s %s).",
        FOCUS_VERSION,
        bill_path,
        output_directory,
        len(charges),
        sum(Decimal(charge["BilledCost"]) for charge in charges),
        CURRENCY,
    )

    charges_by_month: dict[str, list[dict[str, str]]] = {}
    for charge in charges:
        billing_period = charge["BillingPeriodStart"][:7]  # YYYY-MM
        charges_by_month.setdefault(billing_period, []).append(charge)

    focus_paths = []
    for billing_period, month_charges in sorted(charges_by_month.items()):
        started = time.perf_counter()
        focus_rows = [focus_charge_from_generated_charge(charge) for charge in month_charges]
        focus_bytes = focus_csv_bytes(list(FOCUS_BILL_COLUMNS), focus_rows)
        report = validate_focus_data(focus_bytes, FOCUS_VERSION, target=billing_period)
        if not report.ok:
            raise ValueError(
                f"The generated bill for {billing_period} is not valid FOCUS {FOCUS_VERSION}: "
                + "; ".join(report.errors[:5])
            )
        focus_path = (
            output_directory / f"sunstone-focus_{billing_period}_{company_directory.name}.csv"
        )
        focus_path.write_bytes(focus_bytes)
        focus_sha256 = hashlib.sha256(focus_bytes).hexdigest()
        metadata = {
            "FocusVersion": FOCUS_VERSION,
            "SourceSystem": BILL_SOURCE_SYSTEM,
            "SnapshotKey": billing_month_snapshot_key(billing_period),
            "SnapshotMode": "complete-replacement",
            "SourceSha256": focus_sha256,
            "RecordCount": len(focus_rows),
            "BillingPeriod": billing_period,
            "PreparedFrom": str(bill_path),
        }
        metadata_path_for(focus_path).write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        billed_cost_before = sum(Decimal(charge["BilledCost"]) for charge in month_charges)
        billed_cost_after = sum(Decimal(row["BilledCost"]) for row in focus_rows)
        provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source=str(bill_path),
            destination=str(focus_path),
            status="success",
            request_parameters={"Transformation": "generated bill to FOCUS 1.2, one month"},
            row_count=len(focus_rows),
            size_bytes=len(focus_bytes),
            sha256=focus_sha256,
            focus_version=FOCUS_VERSION,
            billing_period=billing_period,
            duration_seconds=time.perf_counter() - started,
            inputs=generation_event_ids,
        )
        logger.info(
            "Wrote the FOCUS %s bill for billing period %s from %s to %s (%d rows before and %d "
            "after; billed cost %s %s before and %s %s after; no rows dropped).",
            FOCUS_VERSION,
            billing_period,
            bill_path,
            focus_path,
            len(month_charges),
            len(focus_rows),
            billed_cost_before,
            CURRENCY,
            billed_cost_after,
            CURRENCY,
        )
        focus_paths.append(focus_path)
    return focus_paths


def load_focus_bill(conn: Any, focus_paths: list[Path], provenance_run: ProvenanceRun) -> int:
    """Load each month's FOCUS file into fact_cost, as `sunstone billing load` does.

    Each month replaces the earlier load of that month (snapshot key billing-month:YYYY-MM),
    so loading twice never duplicates charges. Each month commits on its own. Returns the
    number of charges loaded.
    """
    loaded = 0
    for focus_path in focus_paths:
        metadata_path = metadata_path_for(focus_path)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        started = time.perf_counter()
        load_event = {
            "source_path": focus_path,
            "destination_table": "sunstone.fact_cost",
            "source_system": BILL_SOURCE_SYSTEM,
            "snapshot_key": metadata["SnapshotKey"],
            "dataset": "cost_and_usage",
            "focus_version": FOCUS_VERSION,
            "billing_period": metadata["BillingPeriod"],
        }
        try:
            row_count = ingest_focus(
                conn,
                focus_path,
                version=FOCUS_VERSION,
                source_system=BILL_SOURCE_SYSTEM,
                snapshot_key=metadata["SnapshotKey"],
                metadata_path=metadata_path,
            )
        except Exception as error:
            record_file_load(
                provenance_run,
                **load_event,
                row_count=None,
                duration_seconds=time.perf_counter() - started,
                error=error,
            )
            raise
        record_file_load(
            provenance_run,
            **load_event,
            row_count=row_count,
            duration_seconds=time.perf_counter() - started,
        )
        logger.info(
            "Loaded the FOCUS bill for billing period %s from %s to PostgreSQL table "
            "sunstone.fact_cost (%d rows).",
            metadata["BillingPeriod"],
            focus_path,
            row_count,
        )
        loaded += row_count
    return loaded
