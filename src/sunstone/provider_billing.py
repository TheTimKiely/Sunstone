"""Import complete provider FOCUS snapshots into the existing PostgreSQL model."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from .bulk import bulk_upsert
from .focus_dataset import (
    DATASETS,
    all_columns,
    columns,
    json_object,
    parse_value,
    read_focus_csv,
    sql_column,
    validate_focus_data,
)

TRANSFORMATION_VERSION = "focus-provider-snapshot-v1"
UNALLOCATED_USE_CASE = "UC-UNALLOCATED"


def billing_month_snapshot_key(billing_period: str) -> str:
    """The snapshot key for one whole billing month (YYYY-MM).

    Loading a file under this key replaces the earlier rows that the same
    source system loaded for that month, so loading a month twice never
    duplicates its charges.
    """
    return f"billing-month:{billing_period}"


def billing_period_of_snapshot_key(snapshot_key: str) -> str | None:
    """The billing month (YYYY-MM) of a key made by billing_month_snapshot_key, else None."""
    prefix = billing_month_snapshot_key("")
    return snapshot_key.removeprefix(prefix) if snapshot_key.startswith(prefix) else None


def metadata_path_for(csv_path: Path) -> Path:
    """Where a FOCUS CSV's metadata file is saved: the same name with .metadata.json added.

    For example aws-focus_2026-11_20261124T155047Z.csv has the metadata file
    aws-focus_2026-11_20261124T155047Z.csv.metadata.json beside it.
    """
    return csv_path.with_name(csv_path.name + ".metadata.json")


def destination_table(dataset: str) -> str:
    """The PostgreSQL table a FOCUS dataset is loaded into, such as sunstone.fact_cost."""
    return f"sunstone.{DATASETS[dataset]}"


def ingest_focus(
    conn: Any,
    path: Path,
    *,
    version: str,
    source_system: str,
    snapshot_key: str,
    dataset: str = "cost_and_usage",
    use_case_id: str | None = None,
    workload_id: str | None = None,
    metadata_path: Path | None = None,
    allow_empty: bool = False,
) -> int:
    """Atomically replace a complete, named source scope, retaining batch history.

    A snapshot key must consistently identify the same nonoverlapping scope
    (e.g. one billing account/project/month). This is not an append/delta loader.
    Identical source rows remain distinct through a deterministic occurrence ID.
    """
    if getattr(conn, "autocommit", False) is True:
        raise ValueError(
            "Provider ingestion requires autocommit=False for atomic snapshot replacement"
        )
    if not source_system.strip() or not snapshot_key.strip():
        raise ValueError("source_system and snapshot_key must be nonblank")
    if use_case_id is not None and not use_case_id.strip():
        raise ValueError("use_case_id must be nonblank when supplied")
    if workload_id and not use_case_id:
        raise ValueError("An explicit workload requires an explicit use case")
    # DATA FLOW step 8 (both): load. Read the CSV and its metadata file, validate them against
    # the FOCUS catalogue, then in one transaction: add a row to sunstone.ingestion_batch,
    # upsert every charge into sunstone.fact_cost, and delete this snapshot's older rows.
    # The callers (cli._load_focus_file, gcp_audit sync) record the file_load provenance event.
    data = path.read_bytes()
    metadata_bytes = metadata_path.read_bytes() if metadata_path else None
    metadata = (
        json_object(metadata_bytes.decode("utf-8-sig")) if metadata_bytes is not None else {}
    )
    report = validate_focus_data(
        data, version, dataset, str(path), source_profile=metadata.get("SourceProfile")
    )
    if not report.ok:
        raise ValueError("; ".join(report.errors))
    _, rows = read_focus_csv(data)
    if not rows and not allow_empty:
        raise ValueError("Empty snapshot; pass --allow-empty to intentionally clear this scope")
    if metadata_bytes is not None:
        # Preserve the complete metadata sidecar, plus its own byte fingerprint.
        if metadata.get("FocusVersion", version) != version:
            raise ValueError("Metadata FocusVersion does not match the declared source version")
        if (
            metadata.get("SourceSha256", hashlib.sha256(data).hexdigest())
            != hashlib.sha256(data).hexdigest()
        ):
            raise ValueError("Metadata SourceSha256 does not match the imported file")
        if metadata.get("RecordCount", len(rows)) != len(rows):
            raise ValueError("Metadata RecordCount does not match the imported file")
        if metadata.get("SnapshotMode", "complete-replacement") != "complete-replacement":
            raise ValueError("This importer requires a complete replacement snapshot, not a delta")
        # Files from `sunstone billing download` record where they came from; a load must not
        # file their charges under a different source or month.
        if metadata.get("SourceSystem", source_system) != source_system:
            raise ValueError(
                f"Metadata SourceSystem {metadata['SourceSystem']!r} does not match the "
                f"source system {source_system!r}"
            )
        if metadata.get("SnapshotKey", snapshot_key) != snapshot_key:
            raise ValueError(
                f"Metadata SnapshotKey {metadata['SnapshotKey']!r} does not match the "
                f"snapshot key {snapshot_key!r}"
            )
    definitions = columns(version, dataset)
    table = DATASETS[dataset]  # Only catalog-defined identifiers enter SQL.
    snapshot_id = uuid5(NAMESPACE_URL, json.dumps([source_system, dataset, snapshot_key]))
    batch_id = uuid4()
    counts: Counter[str] = Counter()
    try:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(snapshot_id),))
        conn.execute(
            """
            INSERT INTO sunstone.ingestion_batch (
                ingestion_batch_id, domain, source_filename, source_sha256,
                record_count, transformation_version, focus_dataset, focus_version,
                source_system, source_snapshot_key, source_metadata,
                source_metadata_filename, source_metadata_sha256
            ) VALUES (
                %(ingestion_batch_id)s, %(domain)s, %(source_filename)s, %(source_sha256)s,
                %(record_count)s, %(transformation_version)s, %(focus_dataset)s, %(focus_version)s,
                %(source_system)s, %(source_snapshot_key)s, %(source_metadata)s,
                %(source_metadata_filename)s, %(source_metadata_sha256)s
            )
            """,
            {
                "ingestion_batch_id": batch_id,
                "domain": "cost" if dataset == "cost_and_usage" else dataset,
                "source_filename": path.name,
                "source_sha256": hashlib.sha256(data).hexdigest(),
                "record_count": len(rows),
                "transformation_version": TRANSFORMATION_VERSION,
                "focus_dataset": dataset,
                "focus_version": version,
                "source_system": source_system,
                "source_snapshot_key": snapshot_key,
                "source_metadata": metadata_bytes.decode("utf-8-sig")
                if metadata_bytes is not None
                else None,
                "source_metadata_filename": metadata_path.name if metadata_path else None,
                "source_metadata_sha256": hashlib.sha256(metadata_bytes).hexdigest()
                if metadata_bytes is not None
                else None,
            },
        )
        conn.execute(
            """
            INSERT INTO sunstone.provider_billing_snapshot (
                snapshot_id, source_system, snapshot_key, focus_dataset, latest_ingestion_batch_id
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (snapshot_id) DO UPDATE SET
                latest_ingestion_batch_id = EXCLUDED.latest_ingestion_batch_id
            """,
            (snapshot_id, source_system, snapshot_key, dataset, batch_id),
        )
        # Set absent/version-removed columns to NULL on a refresh as well.
        database_columns = sorted({sql_column(name) for name in all_columns(dataset)})
        id_column = "cost_id" if dataset == "cost_and_usage" else "record_id"
        fact_columns = [
            id_column,
            *database_columns,
            "focus_version",
            "source_system",
            "source_record_id",
            "ingestion_batch_id",
            "provider_snapshot_id",
            "source_payload",
        ]
        if dataset == "cost_and_usage":
            fact_columns += ["use_case_id", "workload_id", "evidence_class"]

        def records():
            for row in rows:
                raw_json = json.dumps(
                    row, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
                digest = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
                counts[digest] += 1
                identity = f"{digest}:{counts[digest]}"
                values = dict.fromkeys(database_columns)
                values.update(
                    {
                        sql_column(name): parse_value(row.get(name), definition)
                        for name, definition in definitions.items()
                    }
                )
                # ServiceProviderName replaces ProviderName in FOCUS 1.3, without
                # changing Sunstone's existing analytical column name.
                values.update(
                    {
                        id_column: "FOCUS-" + str(uuid5(snapshot_id, identity)),
                        "focus_version": version,
                        "source_system": source_system,
                        "source_record_id": f"{snapshot_key}:{identity}",
                        "ingestion_batch_id": batch_id,
                        "provider_snapshot_id": snapshot_id,
                        "source_payload": raw_json,
                    }
                )
                if dataset == "cost_and_usage":
                    assigned_use_case = (
                        use_case_id or row.get("x_SunstoneUseCaseId") or UNALLOCATED_USE_CASE
                    )
                    assigned_workload = workload_id or row.get("x_SunstoneWorkloadId") or None
                    if assigned_workload and assigned_use_case == UNALLOCATED_USE_CASE:
                        raise ValueError("A source workload requires an explicit use case")
                    values.update(
                        use_case_id=assigned_use_case,
                        workload_id=assigned_workload,
                        evidence_class="FINANCIAL",
                    )
                yield values

        # DATA FLOW step 8 (both): the per-row transformation. Each FOCUS column is parsed to
        # its SQL type, the raw row is kept in source_payload, and unattributed charges get
        # use_case_id UC-UNALLOCATED. bulk_upsert COPYs the rows into fact_cost.
        bulk_upsert(
            conn,
            table,
            fact_columns,
            records(),
            id_column=id_column,
            dimensions=dataset == "cost_and_usage",
            provider_column="provider_name" if dataset == "cost_and_usage" else None,
        )
        # Remove revised/omitted rows only from this source's named snapshot.
        # Concurrent refreshes of the same scope serialize on the advisory lock.
        conn.execute(
            f"DELETE FROM sunstone.{table} WHERE provider_snapshot_id = %s AND ingestion_batch_id <> %s",
            (snapshot_id, batch_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(rows)
