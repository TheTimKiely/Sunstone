"""Load provider-reported usage metrics into PostgreSQL.

Provider-reported usage metrics are totals per hour or day from a provider's monitoring
service or admin API, such as Amazon Bedrock's hourly token counts in CloudWatch, or
Anthropic's and OpenAI's daily token counts. They go into
sunstone.provider_usage_metric, apart from charges (fact_cost) and per-request records
(fact_ai_usage).

Loading is repeatable: a load replaces the month's earlier rows from the same source and
regions, so loading a month twice, or after CloudWatch revised an hour, never duplicates.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from sunstone.billing import anthropic_costs, openai_costs
from sunstone.usage import aws_bedrock_metrics

TRANSFORMATION_VERSION = "provider-usage-metric-v1"
DESTINATION_TABLE = "sunstone.provider_usage_metric"
DOMAIN = "provider_usage_metric"  # the sunstone.ingestion_batch domain for these loads

INSERT_BATCH_SQL = """
INSERT INTO sunstone.ingestion_batch (
    ingestion_batch_id, domain, source_filename, source_sha256, record_count,
    transformation_version, source_system, source_snapshot_key, source_metadata,
    source_metadata_filename, source_metadata_sha256
) VALUES (
    %(ingestion_batch_id)s, %(domain)s, %(source_filename)s, %(source_sha256)s,
    %(record_count)s, %(transformation_version)s, %(source_system)s, %(source_snapshot_key)s,
    %(source_metadata)s, %(source_metadata_filename)s, %(source_metadata_sha256)s
)
"""

# Replace the month's earlier rows from this source, in the regions this download read.
DELETE_EARLIER_ROWS_SQL = """
DELETE FROM sunstone.provider_usage_metric
WHERE source_system = %s
    AND billing_period = %s
    AND region_id = ANY(%s)
"""

INSERT_ROW_SQL = """
INSERT INTO sunstone.provider_usage_metric (
    provider, source_system, service_name, region_id, model_id, metric_name, metric_unit,
    period_start, period_end, metric_value, billing_period, ingestion_batch_id
) VALUES (
    %(provider)s, %(source_system)s, %(service_name)s, %(region_id)s, %(model_id)s,
    %(metric_name)s, %(metric_unit)s, %(period_start)s, %(period_end)s, %(metric_value)s,
    %(billing_period)s, %(ingestion_batch_id)s
)
"""


# How each source's saved download becomes rows, by the SourceSystem its metadata records.
USAGE_ROWS_BY_SOURCE_SYSTEM = {
    aws_bedrock_metrics.SOURCE_SYSTEM: aws_bedrock_metrics.usage_rows,
    anthropic_costs.USAGE_SOURCE_SYSTEM: anthropic_costs.usage_rows,
    openai_costs.USAGE_SOURCE_SYSTEM: openai_costs.usage_rows,
}


def row_period(source_system: str) -> str:
    """How long each row of source_system covers, in a word: CloudWatch's rows are hourly, the
    AI providers' admin APIs report by day."""
    return "hourly" if source_system == aws_bedrock_metrics.SOURCE_SYSTEM else "daily"


def usage_rows_of(source_system: str, document: dict[str, Any]) -> list[dict[str, Any]]:
    """The provider_usage_metric rows of one saved download from source_system."""
    if source_system not in USAGE_ROWS_BY_SOURCE_SYSTEM:
        raise ValueError(f"No usage reader for the unknown source system {source_system!r}")
    return USAGE_ROWS_BY_SOURCE_SYSTEM[source_system](document)


def ingest_provider_usage_metrics(conn: Any, path: Path, metadata_path: Path) -> int:
    """Load one saved usage-metrics download, replacing its month's earlier rows.

    The metadata file's SourceSha256 and RecordCount must match the JSON file, or nothing
    is loaded. Everything happens in one transaction: one sunstone.ingestion_batch row, the
    deletion of the earlier rows, and the new rows. Returns the number of rows loaded.
    """
    if getattr(conn, "autocommit", False) is True:
        raise ValueError("Loading usage metrics requires autocommit=False, to replace atomically")
    data = path.read_bytes()
    metadata_bytes = metadata_path.read_bytes()
    metadata = json.loads(metadata_bytes)
    source_sha256 = hashlib.sha256(data).hexdigest()
    if metadata["SourceSha256"] != source_sha256:
        raise ValueError(f"{metadata_path.name} SourceSha256 does not match {path.name}")
    rows = usage_rows_of(metadata["SourceSystem"], json.loads(data))
    if metadata["RecordCount"] != len(rows):
        raise ValueError(
            f"{metadata_path.name} records {metadata['RecordCount']} data points, but "
            f"{path.name} has {len(rows)}"
        )
    batch_id = uuid4()
    try:
        conn.execute(
            INSERT_BATCH_SQL,
            {
                "ingestion_batch_id": batch_id,
                "domain": DOMAIN,
                "source_filename": path.name,
                "source_sha256": source_sha256,
                "record_count": len(rows),
                "transformation_version": TRANSFORMATION_VERSION,
                "source_system": metadata["SourceSystem"],
                "source_snapshot_key": metadata["SnapshotKey"],
                "source_metadata": metadata_bytes.decode("utf-8"),
                "source_metadata_filename": metadata_path.name,
                "source_metadata_sha256": hashlib.sha256(metadata_bytes).hexdigest(),
            },
        )
        conn.execute(
            DELETE_EARLIER_ROWS_SQL,
            (metadata["SourceSystem"], metadata["BillingPeriod"], metadata["Regions"]),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                INSERT_ROW_SQL, [{**row, "ingestion_batch_id": batch_id} for row in rows]
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(rows)
