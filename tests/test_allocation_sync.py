import json
from unittest.mock import Mock

import pytest

from workloads.dashboard.allocation_sync import QUERY_BUDGET, sync_saved_evidence


def test_sync_reuses_real_ingestion_with_explicit_project_and_query_budget(tmp_path, monkeypatch):
    config = tmp_path / "gcp.json"
    config.write_text(json.dumps({"gcp_project": "selected-project"}), encoding="utf-8")
    report = {"status": "COMPLETE"}
    reader = Mock(return_value=report)
    monkeypatch.setattr("workloads.dashboard.allocation_sync.sync_usage_gcp", reader)
    assert (
        sync_saved_evidence(
            "selected-project",
            "2026-11",
            config_path=config,
            usage_root=tmp_path / "runs",
            output_root=tmp_path / "audits",
        )
        == report
    )
    assert reader.call_count == 1
    kwargs = reader.call_args.kwargs
    assert kwargs["ingest"] and kwargs["telemetry"] and kwargs["period"] == "2026-11"
    assert kwargs["maximum_bytes_billed"] == QUERY_BUDGET == 268435456
    with pytest.raises(ValueError, match="differs"):
        sync_saved_evidence("wrong-project", "2026-11", config_path=config, usage_root=tmp_path)
    assert reader.call_count == 1
