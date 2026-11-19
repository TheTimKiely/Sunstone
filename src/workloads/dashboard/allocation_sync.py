"""Explicit, bounded reuse of Sunstone's existing GCP sync/ingestion workflow."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from sunstone.billing.gcp_audit import DEFAULT_CONFIG, sync_usage_gcp
from sunstone.config import REPO_ROOT

QUERY_BUDGET = 256 * 1024 * 1024


def sync_saved_evidence(
    project: str,
    period: str,
    *,
    usage_root: Path,
    output_root: Path = REPO_ROOT / "data/local/usage-audits",
    config_path: Path = DEFAULT_CONFIG,
    emit: Callable[[str], None] = print,
) -> dict:
    configured = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if configured["gcp_project"] != project:
        raise ValueError(
            "Selected project differs from gcp_config.json; align the project before syncing"
        )
    return sync_usage_gcp(
        config_path=config_path,
        period=period,
        telemetry=True,
        ingest=True,
        usage_root=usage_root,
        output_root=output_root,
        maximum_bytes_billed=QUERY_BUDGET,
        emit=emit,
    )
