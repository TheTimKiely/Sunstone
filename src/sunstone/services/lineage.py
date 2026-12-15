"""What each service reads and computes, for trace_result and for as_of.

trace_result rebuilds an answer's lineage from this registry and its result ID, with nothing
stored: the queries the service runs (SQL text, as the data access layer runs it), the tables
whose file loads the provenance log records, the kinds of data whose last load is the
answer's as_of, and the catalog metrics it computes.
"""

from __future__ import annotations

from dataclasses import dataclass

from sunstone.company_tables import COMPANY_TABLE_QUERIES
from sunstone.data_access import sunstone_data
from sunstone.data_access.data_snapshot import COST_DATA, OPERATIONS_DATA


@dataclass(frozen=True)
class QueryRead:
    source: str
    sql: str


@dataclass(frozen=True)
class ServiceLineage:
    queries: tuple[QueryRead, ...]
    loaded_tables: tuple[str, ...]  # provenance_events.destination of the files behind it
    data_kinds: tuple[str, ...]  # ingestion_batch.domain values: the answer's as_of
    metrics: tuple[str, ...]  # metric catalog names


SNAPSHOT_QUERIES = (
    QueryRead(sunstone_data.DATA_LOADS_SOURCE, sunstone_data.DATA_LOADS_SQL.strip()),
    QueryRead(sunstone_data.PROVENANCE_TOTALS_SOURCE, sunstone_data.PROVENANCE_TOTALS_SQL.strip()),
)
SPEND_QUERIES = (
    QueryRead(sunstone_data.CHARGES_SOURCE, sunstone_data.CHARGES_SQL.strip()),
    QueryRead(sunstone_data.BILLING_MONTHS_SOURCE, sunstone_data.BILLING_MONTHS_SQL.strip()),
    QueryRead(sunstone_data.GROUP_NAMES_SOURCE, sunstone_data.GROUP_NAMES_SQL.strip()),
)
COMPANY_QUERIES = tuple(
    QueryRead(f"company table {name}", sql.strip()) for name, sql in COMPANY_TABLE_QUERIES.items()
)
COST_TABLES = ("sunstone.fact_cost",)
COMPANY_LOADED_TABLES = (
    "sunstone.fact_cost",
    "sunstone.dim_division",
    "sunstone.dim_project",
    "sunstone.dim_use_case",
    "sunstone.dim_person",
    "sunstone.fact_task",
    "sunstone.fact_ai_usage",
    "sunstone.fact_ai_work_item",
    "sunstone.fact_timesheet",
    "sunstone.fact_payment_error",
    "sunstone.fact_defect",
    "sunstone.fact_lead",
    "sunstone.fact_sales_deal",
    "sunstone.fact_customer_subscription",
    "sunstone.fact_overtime_contractor_month",
    "sunstone.fact_headcount_plan_month",
    "sunstone.fact_ledger_month",
    "sunstone.ref_agency_price",
)
SPEND_METRICS = (
    "ai_spend",
    "cloud_supporting_ai_spend",
    "all_cloud_spend",
    "share_of_spend",
    "spend_change",
)
VALUE_METRICS = (
    "pieces_of_work",
    "hours_saved",
    "staff_time_saved",
    "other_savings",
    "value_created",
    "total_cost_of_ai",
    "savings_minus_total_cost_of_ai",
    "how_sure",
    "verdict",
)

LINEAGE: dict[str, ServiceLineage] = {
    "summarize_spend": ServiceLineage(
        queries=SNAPSHOT_QUERIES + SPEND_QUERIES,
        loaded_tables=COST_TABLES,
        data_kinds=(COST_DATA,),
        metrics=SPEND_METRICS,
    ),
    "get_spend_trend": ServiceLineage(
        queries=SNAPSHOT_QUERIES + SPEND_QUERIES,
        loaded_tables=COST_TABLES,
        data_kinds=(COST_DATA,),
        metrics=SPEND_METRICS,
    ),
    "compare_to_holdout": ServiceLineage(
        queries=SNAPSHOT_QUERIES + COMPANY_QUERIES,
        loaded_tables=COMPANY_LOADED_TABLES,
        data_kinds=(OPERATIONS_DATA, COST_DATA),
        metrics=(
            "pieces_of_work",
            "hours_per_piece_of_work",
            "staff_cost_per_piece_of_work",
            "other_savings_per_piece_of_work",
            "lift",
            "how_sure",
        ),
    ),
    "quantify_value": ServiceLineage(
        queries=SNAPSHOT_QUERIES + COMPANY_QUERIES,
        loaded_tables=COMPANY_LOADED_TABLES,
        data_kinds=(OPERATIONS_DATA, COST_DATA),
        metrics=VALUE_METRICS,
    ),
    "compare_value_created_to_captured": ServiceLineage(
        queries=SNAPSHOT_QUERIES + COMPANY_QUERIES,
        loaded_tables=COMPANY_LOADED_TABLES,
        data_kinds=(OPERATIONS_DATA, COST_DATA),
        metrics=(
            "value_created",
            "value_captured",
            "value_gap",
            "capture_rate",
            "margin_of_extra_deals_won",
            "margin_of_extra_customers_renewed",
        ),
    ),
    "check_data_freshness": ServiceLineage(
        queries=SNAPSHOT_QUERIES
        + (
            QueryRead(
                sunstone_data.PROVENANCE_SUMMARY_SOURCE,
                sunstone_data.PROVENANCE_SUMMARY_SQL.strip(),
            ),
            QueryRead(
                sunstone_data.BILLING_MONTHS_SOURCE, sunstone_data.BILLING_MONTHS_SQL.strip()
            ),
        ),
        loaded_tables=(),
        data_kinds=(),  # every kind: its as_of is the latest load of any data
        metrics=(),
    ),
    "trace_result": ServiceLineage(
        queries=SNAPSHOT_QUERIES
        + (QueryRead(sunstone_data.FILE_LOADS_SOURCE, sunstone_data.FILE_LOADS_SQL.strip()),),
        loaded_tables=(),
        data_kinds=(),
        metrics=(),
    ),
}
# Services that read only Sunstone's own reference files, not the loaded data.
REFERENCE_SERVICES = frozenset({"get_started", "get_metric_definition", "get_reference_document"})
