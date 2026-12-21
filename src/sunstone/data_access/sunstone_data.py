"""Where Sunstone's services get their data: the SunstoneData interface and its PostgreSQL
implementation.

Services take a SunstoneData and call its methods; they never open a connection themselves.
PostgresSunstoneData reads Sunstone's PostgreSQL database read-only. InMemorySunstoneData
(in_memory_data.py) holds the same tables in memory, for tests and for the example company's
files.

The frames use FOCUS column names for charges (ServiceProviderName, BilledCost, ...), as the
prepared company tables do, with each charge's allocation (division_id, project_id,
use_case_id: Sunstone's custom columns x_Division, x_Project and x_UseCase) after them.
Amounts are exact Decimals; a missing amount stays missing (None), never zero.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any, Protocol, TypeVar

import pandas as pd

from sunstone import company_tables
from sunstone.data_access.data_snapshot import DataLoads, DataSnapshot, data_snapshot
from sunstone.data_access.read_only_database import read_frame, read_only_connection
from sunstone.data_access.source_reads import SourceRead, record_source_read
from sunstone.provenance import NOT_AN_EVALUATION_EVENT_SQL

logger = logging.getLogger(__name__)

# The columns of SunstoneData.charges(), in order.
CHARGE_COLUMNS = [
    "ServiceProviderName",
    "ServiceCategory",
    "ServiceName",
    "ChargeCategory",
    "charge_period_start",  # FOCUS ChargePeriodStart, UTC without a zone
    "billing_period",  # FOCUS BillingPeriodStart as YYYY-MM (UTC)
    "BilledCost",
    "EffectiveCost",
    "ListCost",
    "ContractedCost",
    "BillingCurrency",
    "division_id",  # x_Division: the charge's allocation (tag first, then rule); None = Untagged
    "project_id",  # x_Project
    "use_case_id",  # x_UseCase
    "allocation_method",  # tag, rule or untagged
    "is_example_company",  # True for the example company's synthetic bill, False for real ones
]
COST_COLUMNS = ("BilledCost", "EffectiveCost", "ListCost", "ContractedCost")

CHARGES_SOURCE = "sunstone.v_cost_allocated joined to sunstone.fact_cost"
CHARGES_SQL = """
-- Every charge with its four FOCUS cost columns and its allocation. ContractedCost is stored
-- only in fact_cost, so the view is joined to it on cost_id (one row each).
SELECT
    a.provider_name AS "ServiceProviderName",
    a.service_category AS "ServiceCategory",
    a.service_name AS "ServiceName",
    a.charge_category AS "ChargeCategory",
    a.charge_period_start AS "ChargePeriodStart",
    to_char(a.billing_period_start AT TIME ZONE 'UTC', 'YYYY-MM') AS billing_period,
    a.billed_cost AS "BilledCost",
    a.effective_cost AS "EffectiveCost",
    a.list_cost AS "ListCost",
    c.contracted_cost AS "ContractedCost",
    a.billing_currency AS "BillingCurrency",
    a.division_id,
    a.project_id,
    a.use_case_id,
    a.allocation_method,
    -- The example company's generated bill, as opposed to charges loaded from a provider.
    a.source_system LIKE 'sunstone-example:%' AS is_example_company
FROM sunstone.v_cost_allocated AS a
JOIN sunstone.fact_cost AS c ON c.cost_id = a.cost_id
ORDER BY a.charge_period_start, a.cost_id
"""

BILLING_MONTHS_SOURCE = "sunstone.fact_cost"
BILLING_MONTHS_SQL = """
-- Per provider and billing month: how many charges, how many carry an InvoiceId, and the
-- billing period's end, which together say whether the month is still provisional.
SELECT
    provider_name AS "ServiceProviderName",
    to_char(billing_period_start AT TIME ZONE 'UTC', 'YYYY-MM') AS billing_period,
    count(*) AS row_count,
    count(invoice_id) AS invoiced_row_count,
    max(billing_period_end) AS billing_period_end,
    max(charge_period_end) AS data_through
FROM sunstone.fact_cost
GROUP BY 1, 2
ORDER BY 2, 1
"""

GROUP_NAMES_SOURCE = "sunstone.dim_division, sunstone.dim_project and sunstone.dim_use_case"
GROUP_NAMES_SQL = """
-- The name of every division (team), project and use case, in reporting order.
SELECT 'division' AS kind, division_id AS id, division_name AS name, division_id,
       display_order
FROM sunstone.dim_division
UNION ALL
SELECT 'project', project_id, project_name, division_id, display_order
FROM sunstone.dim_project
UNION ALL
SELECT 'use_case', use_case_id, name, division_id, display_order
FROM sunstone.dim_use_case
ORDER BY kind, display_order NULLS LAST, id
"""

DATA_LOADS_SOURCE = "sunstone.ingestion_batch"
DATA_LOADS_SQL = """
-- When each kind of data was last loaded, and how many loads there have been.
SELECT domain AS kind, count(*) AS batch_count, max(ingested_at) AS last_loaded_at
FROM sunstone.ingestion_batch
GROUP BY domain
ORDER BY domain
"""

PROVENANCE_TOTALS_SOURCE = "sunstone.provenance_events"
PROVENANCE_TOTALS_SQL = f"""
-- Evaluation runs' events are left out: no spend or value figure comes from them.
SELECT count(*) AS event_count, max(event_time_utc) AS last_event_at
FROM sunstone.provenance_events
WHERE {NOT_AN_EVALUATION_EVENT_SQL}
"""

PROVENANCE_SUMMARY_SOURCE = "sunstone.provenance_events"
PROVENANCE_SUMMARY_SQL = f"""
-- Per provider, kind of event, outcome and billing month: how many events, and the latest.
-- Sources (bucket names, paths, project IDs) are left out: they can identify accounts.
-- Evaluation runs' events are left out: no spend or value figure comes from them.
SELECT
    provider,
    event_type,
    status,
    billing_period,
    count(*) AS event_count,
    max(event_time_utc) AS last_event_at
FROM sunstone.provenance_events
WHERE {NOT_AN_EVALUATION_EVENT_SQL}
GROUP BY provider, event_type, status, billing_period
ORDER BY last_event_at DESC
"""

FILE_LOADS_SOURCE = "sunstone.provenance_events"
FILE_LOADS_SQL = """
-- Successful loads of a file into these tables, newest first. Only the file's name is kept,
-- not its folder.
SELECT
    provider,
    destination,
    billing_period,
    event_time_utc,
    row_count,
    size_bytes,
    sha256,
    regexp_replace(source, '^.*[\\\\/]', '') AS source_file_name
FROM sunstone.provenance_events
WHERE event_type = 'file_load'
    AND status = 'success'
    AND destination = ANY(%s)
ORDER BY event_time_utc DESC
"""

# The tables each company table query reads, for lineage: the table after FROM.
_FROM_TABLE = re.compile(r"\bFROM\s+(sunstone\.\w+)", re.IGNORECASE)
# How long a cached read is reused while the snapshot is unchanged (seconds). Some changes,
# such as new allocation rules, do not write an ingestion batch, so the cache also expires.
CACHE_SECONDS = 300


class SunstoneData(Protocol):
    """What the services read. Every method only reads."""

    description: str

    def snapshot(self) -> DataSnapshot:
        """The version of the loaded data, and when each kind was last loaded."""
        ...

    def charges(self) -> pd.DataFrame:
        """Every charge, in CHARGE_COLUMNS."""
        ...

    def billing_months(self) -> pd.DataFrame:
        """Per provider and billing month: row_count, invoiced_row_count, billing_period_end,
        data_through (UTC datetimes)."""
        ...

    def group_names(self) -> pd.DataFrame:
        """Columns kind (division, project or use_case), id, name, division_id."""
        ...

    def company_tables(self) -> dict[str, pd.DataFrame]:
        """The example company's tables, prepared for the value calculations
        (sunstone.company_tables.prepare_input_tables)."""
        ...

    def provenance_summary(self) -> pd.DataFrame:
        """Columns provider, event_type, status, billing_period, event_count, last_event_at."""
        ...

    def file_loads(self, destinations: Sequence[str]) -> pd.DataFrame:
        """Successful file loads into these tables, newest first: provider, destination,
        billing_period, event_time_utc, row_count, size_bytes, sha256, source_file_name."""
        ...


def charges_from_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Charges as read (ChargePeriodStart with its zone) in CHARGE_COLUMNS: the charge period's
    start in UTC without a zone, as the prepared company tables hold it."""
    charges = frame.copy()
    charges["charge_period_start"] = pd.to_datetime(
        charges.pop("ChargePeriodStart"), utc=True
    ).dt.tz_localize(None)
    for column in COST_COLUMNS:
        charges[column] = charges[column].astype(object).where(charges[column].notna(), None)
    return charges[CHARGE_COLUMNS]


_CachedT = TypeVar("_CachedT")


class PostgresSunstoneData:
    """Sunstone's PostgreSQL database, read-only. Slow reads are cached per data snapshot."""

    def __init__(self, database_url: str, describe_connection: str) -> None:
        self._database_url = database_url
        self.description = f"PostgreSQL {describe_connection}, schema sunstone (read-only)"
        # name -> (snapshot version, monotonic time read, value)
        self._cache: dict[str, tuple[str, float, Any]] = {}
        self._cache_lock = threading.Lock()

    def _read(self, source: str, sql: str, params: Sequence[object] | None = None) -> pd.DataFrame:
        with read_only_connection(self._database_url) as conn:
            return read_frame(conn, source, sql, params)

    def _cached(self, name: str, read: Callable[[], _CachedT]) -> _CachedT:
        """read()'s result, reused while the snapshot is unchanged and the cache is fresh."""
        version = self.snapshot().version
        with self._cache_lock:
            cached = self._cache.get(name)
            if (
                cached is not None
                and cached[0] == version
                and time.monotonic() - cached[1] < CACHE_SECONDS
            ):
                logger.info("Reused %s from the cache (data snapshot %s).", name, version)
                return cached[2]
        value = read()
        with self._cache_lock:
            self._cache[name] = (version, time.monotonic(), value)
        return value

    def snapshot(self) -> DataSnapshot:
        with read_only_connection(self._database_url) as conn:
            loads = read_frame(conn, DATA_LOADS_SOURCE, DATA_LOADS_SQL)
            totals = read_frame(conn, PROVENANCE_TOTALS_SOURCE, PROVENANCE_TOTALS_SQL)
        return data_snapshot(
            [
                DataLoads(
                    kind=row.kind,
                    batch_count=int(row.batch_count),
                    last_loaded_at=row.last_loaded_at,
                )
                for row in loads.itertuples(index=False)
            ],
            provenance_event_count=int(totals["event_count"].iloc[0]),
            last_provenance_event_at=totals["last_event_at"].iloc[0],
        )

    def charges(self) -> pd.DataFrame:
        return self._cached(
            "charges", lambda: charges_from_rows(self._read(CHARGES_SOURCE, CHARGES_SQL))
        ).copy()

    def billing_months(self) -> pd.DataFrame:
        return self._read(BILLING_MONTHS_SOURCE, BILLING_MONTHS_SQL)

    def group_names(self) -> pd.DataFrame:
        names = self._read(GROUP_NAMES_SOURCE, GROUP_NAMES_SQL)
        return names[["kind", "id", "name", "division_id"]]

    def company_tables(self) -> dict[str, pd.DataFrame]:
        tables = self._cached("company tables", self._read_company_tables)
        return {name: frame.copy() for name, frame in tables.items()}

    def _read_company_tables(self) -> dict[str, pd.DataFrame]:
        with read_only_connection(self._database_url) as conn:
            tables = company_tables.read_company_tables(conn)
        for table_name, frame in tables.items():
            match = _FROM_TABLE.search(company_tables.COMPANY_TABLE_QUERIES[table_name])
            record_source_read(
                SourceRead(
                    source=match.group(1) if match else table_name,
                    rows=len(frame),
                    size_bytes=len(frame.to_csv(index=False).encode("utf-8")),
                ),
                f"the value calculations' {table_name} table",
            )
        return company_tables.prepare_input_tables(tables)

    def provenance_summary(self) -> pd.DataFrame:
        return self._read(PROVENANCE_SUMMARY_SOURCE, PROVENANCE_SUMMARY_SQL)

    def file_loads(self, destinations: Sequence[str]) -> pd.DataFrame:
        return self._read(FILE_LOADS_SOURCE, FILE_LOADS_SQL, [list(destinations)])
