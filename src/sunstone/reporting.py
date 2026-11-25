"""Read-only reports from Sunstone's PostgreSQL tables, shared by the dashboards.

The AI value explorer (src/workloads/metrics_dashboard/) reads provider charges, billing
status and provider usage metrics through these functions, so each query is written once.
Every function opens a read-only transaction and changes nothing.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sunstone import billing_status
from sunstone.config import Settings
from sunstone.db import connection

logger = logging.getLogger(__name__)

PROVIDER_CHARGES_SQL = """
-- Every loaded provider charge for one billing month, with the FOCUS columns the dashboards
-- use. Only rows loaded from a provider's FOCUS export (provider_snapshot_id is set), not the
-- Sunstone sample cost file.
SELECT
    c.source_system,
    c.provider_name,
    c.billing_period_start,
    c.charge_period_start,
    c.service_category,
    c.service_name,
    c.charge_category,
    c.billing_currency,
    c.billed_cost,
    c.effective_cost,
    c.list_cost,
    c.tags
FROM sunstone.fact_cost AS c
WHERE c.provider_snapshot_id IS NOT NULL
    AND c.billing_period_start >= %s
    AND c.billing_period_start < %s
ORDER BY c.charge_period_start, c.cost_id
"""

PROVIDER_USAGE_METRIC_SQL = """
-- Hourly provider-reported usage for one billing month, such as Amazon Bedrock calls and
-- tokens per model from CloudWatch (loaded by `sunstone usage download aws`).
SELECT
    provider,
    service_name,
    region_id,
    model_id,
    metric_name,
    metric_unit,
    period_start,
    metric_value
FROM sunstone.provider_usage_metric
WHERE billing_period = %s
ORDER BY period_start, region_id, model_id, metric_name
"""


def billing_month_bounds(billing_period: str) -> tuple[datetime, datetime]:
    """The first moment of a billing month and of the next one (start included, end not)."""
    start = datetime.strptime(billing_period, "%Y-%m").replace(tzinfo=UTC)
    return start, (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def read_provider_charges(billing_period: str) -> list[dict[str, Any]]:
    """Every loaded provider charge for one billing month, read-only.

    Each row also gets "provider" (aws or gcp) and "provider_label" (AWS or Google Cloud),
    from the start of its source_system.
    """
    started = time.monotonic()
    start, end = billing_month_bounds(billing_period)
    with connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = _dict_rows(conn.execute(PROVIDER_CHARGES_SQL, (start, end)))
    for row in rows:
        row["provider"] = billing_status.provider_of(row["source_system"])
        row["provider_label"] = billing_status.PROVIDER_LABELS.get(
            row["provider"], row["provider"]
        )
    logger.info(
        "Read %d provider charge row(s) for billing period %s from PostgreSQL table "
        "sunstone.fact_cost in %.1f seconds.",
        len(rows),
        billing_period,
        time.monotonic() - started,
    )
    return rows


def read_billing_status(
    billing_period: str, provider_codes: tuple[str, ...]
) -> list[billing_status.MonthStatus]:
    """The `sunstone billing check` results for one billing month and providers (aws, gcp).

    The same checks as the command, read-only, except the S3 listing: a dashboard page
    should not call AWS.
    """
    settings = Settings.from_env()
    now = datetime.now(UTC)
    with connection() as conn:
        months = [
            month
            for month in billing_status.read_loaded_months(conn)
            if month.billing_period == billing_period and month.provider in provider_codes
        ]
    return [billing_status.check_loaded_month(month, settings, now, None) for month in months]


def read_provider_usage_metrics(billing_period: str) -> list[dict[str, Any]] | None:
    """Hourly provider-reported usage rows for one billing month, read-only.

    Returns None when the table does not exist yet, because `sunstone db init` has not added
    it, so a page can say so rather than fail.
    """
    with connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        table_exists = conn.execute(
            "SELECT to_regclass('sunstone.provider_usage_metric') IS NOT NULL"
        ).fetchone()[0]
        if not table_exists:
            return None
        return _dict_rows(conn.execute(PROVIDER_USAGE_METRIC_SQL, (billing_period,)))


def _dict_rows(cursor: Any) -> list[dict[str, Any]]:
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
