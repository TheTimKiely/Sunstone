"""Read imported financial evidence and downloaded audits for the dashboard.

No source discovery, model execution, migrations or ingestion occurs here.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sunstone.billing.gcp_audit import period_bounds
from sunstone.config import REPO_ROOT

# The exact Decimal helpers live with the metrics; the dashboard's other pages (tokens,
# quantities, price estimates) still call them as data.decimal_value and data.total.
from sunstone.metrics import decimal_value
from sunstone.metrics import exact_decimal_sum as total
from workloads.dashboard.data import read_artifact

__all__ = ["decimal_value", "total"]  # re-exported for the other dashboard pages

DEFAULT_AUDIT_ROOTS = (
    REPO_ROOT / "data/local/usage-audits",
    REPO_ROOT / "data/local/billing-audits",
)
PREVIEW_BYTES = 32 * 1024 * 1024
MAX_ROWS = 10000

# The billing providers the Billing page can show, named as FOCUS ProviderName names them.
GOOGLE_CLOUD = "Google Cloud"
AWS = "AWS"
BILLING_PROVIDERS = (GOOGLE_CLOUD, AWS)
# How a loaded charge's provider is recognised: `sunstone billing load` records a source_system
# that starts with this prefix (see ingest_source_system in sunstone/billing/aws_focus.py and
# sunstone/billing/gcp_focus.py).
SOURCE_SYSTEM_PREFIX_BY_PROVIDER = {GOOGLE_CLOUD: "gcp-focus:", AWS: "aws-focus:"}
# The provider codes Sunstone's billing status check and provenance use for each provider.
PROVIDER_CODE_BY_PROVIDER = {GOOGLE_CLOUD: "gcp", AWS: "aws"}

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


def read_billing_status(period: str, providers: tuple[str, ...]) -> list[Any]:
    """The `sunstone billing check` results for one billing month and the chosen providers.

    The same checks as the command, read-only, except the S3 listing: a page view should not
    call AWS. Returns billing_status.MonthStatus results.
    """
    from sunstone import billing_status
    from sunstone.config import Settings
    from sunstone.db import connection

    codes = {PROVIDER_CODE_BY_PROVIDER[provider] for provider in providers}
    settings = Settings.from_env()
    now = datetime.now(UTC)
    with connection() as conn:
        months = [
            month
            for month in billing_status.read_loaded_months(conn)
            if month.billing_period == period and month.provider in codes
        ]
    return [billing_status.check_loaded_month(month, settings, now, None) for month in months]


def read_provider_usage_metrics(period: str) -> list[dict] | None:
    """Hourly provider-reported usage rows for one billing month, read-only.

    Returns None when the table does not exist yet, because `sunstone db init` has not added
    it, so the page can say so rather than fail.
    """
    from sunstone.db import connection

    with connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        table_exists = conn.execute(
            "SELECT to_regclass('sunstone.provider_usage_metric') IS NOT NULL"
        ).fetchone()[0]
        if not table_exists:
            return None
        cursor = conn.execute(PROVIDER_USAGE_METRIC_SQL, (period,))
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


@dataclass(frozen=True)
class Audit:
    directory: Path
    report: dict
    error: str | None = None


def discover_audits(roots: list[Path] | tuple[Path, ...] = DEFAULT_AUDIT_ROOTS) -> list[Audit]:
    found = []
    seen = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.glob("*/audit.json"):
            if path.parent.resolve() in seen:
                continue
            seen.add(path.parent.resolve())
            try:
                report = json.loads(read_artifact(path.parent, "audit.json", PREVIEW_BYTES))
                if not isinstance(report, dict):
                    raise ValueError("Audit report must contain an object")
                found.append(Audit(path.parent, report))
            except (ValueError, OSError) as exc:
                found.append(Audit(path.parent, {}, str(exc)))
    return sorted(
        found,
        key=lambda audit: str(audit.report.get("started_at") or audit.directory.name),
        reverse=True,
    )


def select_audits(audits: list[Audit], project: str, period: str) -> list[Audit]:
    return [
        audit
        for audit in audits
        if not audit.error
        and audit.report.get("project") == project
        and audit.report.get("billing_period") == period
    ]


def evidence(audit: Audit, filename: str, expected_hash: str | None = None) -> bytes:
    data = read_artifact(audit.directory, filename, PREVIEW_BYTES)
    if expected_hash and hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError(f"{filename}: SHA-256 does not match the audit report")
    return data


def _csv(audit: Audit, filename: str, expected_hash: str | None) -> list[dict]:
    data = evidence(audit, filename, expected_hash)
    csv.field_size_limit(PREVIEW_BYTES)
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    if len(rows) > MAX_ROWS:
        raise ValueError(
            f"File exceeds the {MAX_ROWS:,}-record dashboard limit; no partial totals are displayed"
        )
    return rows


def downloaded_data(audits: list[Audit]) -> dict:
    """Choose one snapshot per evidence domain; never sum repeated downloads."""
    costs, usage = [], []
    cost_audit = next(
        (audit for audit in audits if (audit.directory / "provider-focus.csv").is_file()), None
    )
    usage_audit = next(
        (audit for audit in audits if (audit.directory / "ai_usage.csv").is_file()), None
    )
    # A newer empty audit must not be presented as an earlier available bill.
    latest = audits[0] if audits else None
    if latest and latest.report.get("focus", {}).get("status") in {
        "EMPTY",
        "OTHER_PERIOD",
        "NO_VISIBLE_EXPORT",
    }:
        cost_audit = None
    if cost_audit:
        rows = _csv(
            cost_audit, "provider-focus.csv", cost_audit.report.get("focus", {}).get("sha256")
        )
        for row in rows:
            if not row.get("BillingCurrency") or not row.get("ChargePeriodStart"):
                raise ValueError("Provider CSV is missing billing currency or charge timestamps")
            for field in ("BilledCost", "EffectiveCost"):
                if decimal_value(row.get(field)) is None:
                    raise ValueError(f"Provider CSV is missing {field}")
        costs = [
            {
                **row,
                "charge_period_start": row.get("ChargePeriodStart"),
                "billing_currency": row.get("BillingCurrency"),
                "billed_cost": row.get("BilledCost"),
                "effective_cost": row.get("EffectiveCost"),
                "list_cost": row.get("ListCost"),
                "contracted_cost": row.get("ContractedCost"),
                "service_name": row.get("ServiceName"),
                "sku_id": row.get("SkuId"),
                "consumed_quantity": row.get("ConsumedQuantity"),
                "consumed_unit": row.get("ConsumedUnit"),
                "charge_category": row.get("ChargeCategory"),
                # Downloaded audits exist only for Google Cloud.
                "provider": GOOGLE_CLOUD,
                "source_filename": "provider-focus.csv",
                "source_sha256": cost_audit.report.get("focus", {}).get("sha256"),
            }
            for row in rows
        ]
    if usage_audit:
        meta = usage_audit.report.get("application_usage") or usage_audit.report.get("usage") or {}
        usage = _csv(usage_audit, "ai_usage.csv", meta.get("sha256"))
    return {
        "costs": costs,
        "usage": usage,
        "cost_audit": cost_audit,
        "usage_audit": usage_audit,
        "latest_audit": latest,
        "source": "Downloaded audit",
        "unattributed_usage": 0,
    }


def provider_cost_filter(
    providers: tuple[str, ...], gcp_project: str, aws_account_id: str | None
) -> tuple[str, list[str]]:
    """The SQL condition, and its parameters, that selects fact_cost rows for the chosen providers.

    Google Cloud rows are limited to one project (FOCUS SubAccountId). AWS rows are limited to
    one account when aws_account_id is given, and include every loaded account when it is not.
    The values are returned as parameters, never pasted into the SQL text.
    """
    if not providers:
        raise ValueError("Choose at least one billing provider.")
    conditions: list[str] = []
    parameters: list[str] = []
    for provider in providers:
        if provider not in SOURCE_SYSTEM_PREFIX_BY_PROVIDER:
            raise ValueError(
                f"Unknown billing provider {provider!r}; expected one of {BILLING_PROVIDERS}."
            )
        prefix = SOURCE_SYSTEM_PREFIX_BY_PROVIDER[provider] + "%"
        sub_account_id = gcp_project if provider == GOOGLE_CLOUD else aws_account_id
        if sub_account_id:
            conditions.append("(c.source_system LIKE %s AND c.sub_account_id = %s)")
            parameters += [prefix, sub_account_id]
        else:
            conditions.append("(c.source_system LIKE %s)")
            parameters.append(prefix)
    return "(" + " OR ".join(conditions) + ")", parameters


def provider_of(source_system: str) -> str:
    """The provider name for a loaded charge, from its source_system prefix."""
    for provider, prefix in SOURCE_SYSTEM_PREFIX_BY_PROVIDER.items():
        if source_system.startswith(prefix):
            return provider
    raise ValueError(f"source_system {source_system!r} does not belong to a known provider.")


def read_postgres(
    project: str,
    period: str,
    providers: tuple[str, ...] = (GOOGLE_CLOUD,),
    aws_account_id: str | None = None,
) -> dict:
    """A bounded, read-only snapshot of actual imports; exclude demo charges.

    providers chooses whose charges are read; the Billing page passes the ticked providers.
    Application usage is read only when Google Cloud is chosen, because it is Vertex AI data.
    Older application records without a project attribute are reported
    separately instead of silently attributing them to the selected project.
    """
    from sunstone.db import connection

    start, end = period_bounds(period)
    provider_condition, provider_parameters = provider_cost_filter(
        providers, project, aws_account_id
    )

    def rows(conn, sql, params):
        cursor = conn.execute(sql, params)
        records = [
            dict(zip([col.name for col in cursor.description], row, strict=True))
            for row in cursor.fetchall()
        ]
        if len(records) > MAX_ROWS:
            raise ValueError(
                f"More than {MAX_ROWS:,} imported records in this scope; no partial totals are displayed"
            )
        return records

    # DATA FLOW step 9 (both): the dashboard's read from PostgreSQL. A read-only SELECT of
    # sunstone.fact_cost joined to sunstone.ingestion_batch for one billing month, limited to
    # the chosen providers by provider_cost_filter (Google Cloud project, AWS account).
    connect: Any = connection
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '15s'")
        conn.execute("SET LOCAL lock_timeout = '3s'")
        costs = rows(
            conn,
            f"""SELECT c.*, b.source_filename, b.source_sha256,
            b.record_count AS batch_record_count, b.transformation_version,
            b.ingested_at AS batch_ingested_at, b.source_metadata
            FROM sunstone.fact_cost c LEFT JOIN sunstone.ingestion_batch b USING (ingestion_batch_id)
            WHERE c.provider_snapshot_id IS NOT NULL
            AND {provider_condition}
            AND c.billing_period_start >= %s AND c.billing_period_start < %s
            ORDER BY c.charge_period_start, c.cost_id LIMIT %s""",
            (*provider_parameters, start, end, MAX_ROWS + 1),
        )
        for cost in costs:
            cost["provider"] = provider_of(cost["source_system"])
        if GOOGLE_CLOUD not in providers:
            return {
                "source": "PostgreSQL imports",
                "costs": costs,
                "usage": [],
                "unattributed_usage": 0,
                "loaded_at": datetime.now(UTC).isoformat(),
            }
        usage = rows(
            conn,
            """SELECT u.*, b.source_filename, b.source_sha256,
            b.record_count AS batch_record_count, b.transformation_version, b.ingested_at AS batch_ingested_at
            FROM sunstone.fact_ai_usage u LEFT JOIN sunstone.ingestion_batch b USING (ingestion_batch_id)
            WHERE u.source_system='gcp-vertex-ai' AND u.provider='gcp' AND u.occurred_at >= %s AND u.occurred_at < %s
            AND coalesce(u.metadata->>'sunstone_project_id', u.metadata->>'project_id', u.metadata->>'project') = %s
            ORDER BY u.occurred_at, u.usage_id LIMIT %s""",
            (start, end, project, MAX_ROWS + 1),
        )
        unknown = conn.execute(
            """SELECT count(*) FROM sunstone.fact_ai_usage
            WHERE source_system='gcp-vertex-ai' AND provider='gcp' AND occurred_at >= %s AND occurred_at < %s
            AND coalesce(metadata->>'sunstone_project_id', metadata->>'project_id', metadata->>'project') IS NULL""",
            (start, end),
        ).fetchone()[0]
    return {
        "source": "PostgreSQL imports",
        "costs": costs,
        "usage": usage,
        "unattributed_usage": unknown,
        "loaded_at": datetime.now(UTC).isoformat(),
    }


def monitoring_points(payload: dict) -> list[dict]:
    """Plot provider series separately; counts, tokens and latency never mix."""
    from sunstone.gcp_telemetry import METRIC_SPECS

    result = []
    for metric in payload.get("metrics", []):
        spec = METRIC_SPECS.get(
            metric.get("metric_type"), ("Other", metric.get("metric_type"), "provider units")
        )
        for series in metric.get("time_series", []):
            labels = series.get("metric", {}).get("labels", {})
            resource = series.get("resource", {}).get("labels", {})
            resource_type = series.get("resource", {}).get("type", "")
            identity = hashlib.sha256(
                json.dumps([labels, resource, resource_type], sort_keys=True).encode()
            ).hexdigest()[:6]
            # Prefer the actual VM, bucket, topic, or model to a repeated project
            # ID. The complete identity still distinguishes less common labels.
            resource_keys = (
                "instance_id",
                "bucket_name",
                "topic_id",
                "subscription_id",
                "model_user_id",
                "model_id",
                "service",
                "job_id",
                "database_id",
                "function_name",
                "cluster_name",
            )
            principal = next(
                (str(resource[key]) for key in resource_keys if resource.get(key)),
                resource_type or "Project",
            )
            discriminator_keys = (
                "type",
                "method",
                "response_code",
                "latency_type",
                "storage_class",
                "state",
                "direction",
                "protocol",
                "service",
            )
            details = [
                f"{key}={labels[key]}"
                for key in discriminator_keys
                if labels.get(key) not in (None, "")
            ]
            if not details:
                details = [
                    f"{key}={value}"
                    for key, value in sorted(labels.items())
                    if value not in (None, "")
                ]
            series_label = " / ".join([principal, *details[:3]]) + f" · {identity}"
            for point in series.get("points", []):
                value = point.get("value", {})
                distribution = value.get("distributionValue")
                number = (
                    distribution.get("mean")
                    if isinstance(distribution, dict)
                    else value.get("int64Value", value.get("doubleValue"))
                )
                result.append(
                    {
                        "Time": point.get("interval", {}).get("endTime"),
                        "Metric": metric.get("metric_type"),
                        "Service": spec[0],
                        "Name": spec[1],
                        "Unit": spec[2],
                        "Series": series_label,
                        "Value": float(number) if number is not None else None,
                        "Distribution count": distribution.get("count")
                        if isinstance(distribution, dict)
                        else None,
                        "Kind": series.get("metricKind"),
                        "Labels": json.dumps(labels, sort_keys=True),
                        "Resource": json.dumps(resource, sort_keys=True),
                        "Resource type": resource_type,
                    }
                )
    return result
