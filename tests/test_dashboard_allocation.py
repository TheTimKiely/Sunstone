import copy
import hashlib
import json
from decimal import Decimal
from unittest.mock import Mock

import streamlit as st
from streamlit.testing.v1 import AppTest

from sunstone.allocation import allocate
from sunstone.config import REPO_ROOT
from workloads.dashboard.allocation_data import (
    allocation_rows,
    destination_series,
    money,
    unallocated_percentage,
)
from workloads.dashboard.allocation_example import example
from workloads.dashboard.allocation_view import recent_local_usage


def metric_amounts(app):
    return [Decimal(metric.value.replace("$", "").replace(",", "")) for metric in app.metric[:3]]


def test_local_legacy_replica_uses_project_verified_by_its_manifest(tmp_path, monkeypatch):
    row = copy.deepcopy(example()["usage"][0])
    metadata = json.loads(row["metadata_json"])
    metadata.pop("sunstone_project_id")
    row["metadata_json"] = json.dumps(metadata)
    monkeypatch.setattr(
        "workloads.dashboard.allocation_view.local_usage",
        Mock(return_value=({"errors": []}, [row])),
    )
    recent_local_usage.clear()
    try:
        _, rows = recent_local_usage(str(tmp_path), "verified-manifest-project", "2026-11")
        assert (
            json.loads(rows[0]["metadata_json"])["sunstone_project_id"]
            == "verified-manifest-project"
        )
    finally:
        recent_local_usage.clear()


def test_dollar_display_keeps_small_amounts_and_does_not_use_scaled_units():
    assert money(Decimal("0.000038"), "USD") == "$0.000038"
    assert money(Decimal("-0.000038"), "USD") == "-$0.000038"
    assert money(Decimal("12345.67"), "USD") == "$12,345.67"
    assert money(Decimal(0), "USD") == "$0.00"
    assert money(Decimal(20), "USD") == "$20.00"
    assert money(None, "USD") == "Not available"


def test_roster_rows_do_not_fabricate_requests_and_counts_deduplicate_replicas():
    snapshot = example()
    result = allocate(snapshot["costs"], snapshot["usage"][:1], method="Provider labels")
    rows = allocation_rows(
        result, snapshot["usage"][:1], snapshot["usage"][:1], ["finance", "sales"], "Department"
    )
    assert rows[0]["Recorded requests"] == 1
    assert rows[1]["Recorded requests"] == 0 and rows[1]["cost"] is None
    assert rows[1]["Status"] == "No requests recorded in this project/month"
    assert rows[-1]["Department"] == "Unallocated" and rows[-1]["cost"] == 8


def test_allocation_chart_does_not_draw_missing_amounts_as_zero():
    rows = [
        {"time": "2026-11-15T12:00:00Z", "destination": None, "amount": None},
        {"time": "2026-11-16T12:00:00Z", "destination": "finance", "amount": Decimal("0.000002")},
    ]
    assert destination_series(rows, ["finance"], 1_000_000) == [
        {"Date": "2026-11-15", "finance": 0.0, "Unallocated": None},
        {"Date": "2026-11-16", "finance": 2.0, "Unallocated": 0.0},
    ]


def test_unallocated_percentage_handles_credits_and_zero_denominator():
    snapshot = example()
    credit = {**snapshot["costs"][-1], "cost_id": "credit", "effective_cost": "-20"}
    result = allocate(snapshot["costs"] + [credit], snapshot["usage"], method="Provider labels")
    assert result["source_total"] == 0
    assert unallocated_percentage(result) == 70  # (8 + 20) / (20 + 20), not a net-cost division.
    assert unallocated_percentage(allocate([], [], method="Provider labels")) is None


def test_trend_keeps_unallocated_when_filtering_and_does_not_invent_unobserved_cost():
    snapshot = example()
    result = allocate(snapshot["costs"], snapshot["usage"], method="Provider labels")
    assert destination_series(result["ledger"], ["finance", "it"], 1) == [
        {"Date": "2026-11-15", "finance": 8.0, "it": None, "Unallocated": 8.0}
    ]


def test_method_selector_compares_both_and_retains_unallocated_cost(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(tmp_path / "no-audits"))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    database = Mock(
        side_effect=AssertionError("The illustrative example must not query or change PostgreSQL")
    )
    monkeypatch.setattr("sunstone.db.connection", database)
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/allocation.py").run()
        app.selectbox(key="allocation:dataset").set_value("Five-department example").run()
        assert not app.exception and not app.error
        assert metric_amounts(app) == [20, 12, 8]
        assert (
            len(app.get("echarts_chart")) == 2
        )  # Request readiness plus the evidenced cost amounts.
        assert app.metric[3].value == "40.0%"
        assert app.selectbox(key="allocation:department").value == "All departments"
        assert app.dataframe[0].value["Department"].tolist() == [
            "Finance",
            "HR",
            "IT",
            "Operations",
            "Sales",
            "Unallocated",
        ]
        assert any("Synthetic learning example" in str(w.value) for w in app.warning)
        app.selectbox(key="allocation:method").set_value("Usage proportions").run()
        assert metric_amounts(app) == [20, 20, 0]
        summary = app.dataframe[0].value
        assert (
            dict(zip(summary["Department"], summary["Reported cost assigned (USD)"], strict=True))[
                "Operations"
            ]
            == "$3.00"
        )
        app.selectbox(key="allocation:department").set_value("finance").run()
        assert metric_amounts(app) == [
            20,
            20,
            0,
        ]  # Display filtering must not redistribute costs or hide gaps.
        assert app.dataframe[0].value["Department"].tolist() == ["Finance", "Unallocated"]
        assert app.dataframe[0].value["Reported cost assigned (USD)"].tolist() == [
            "$8.00",
            "$0.00",
        ]
        app.session_state["allocation:compare"] = True
        app.run()
        assert (
            len(app.get("echarts_chart")) == 1
        )  # Comparison is a plain dollar table, not another graph.
        app.session_state["allocation:trend"] = True
        app.run()
        assert len(app.get("echarts_chart")) == 2
        app.selectbox(key="allocation:level").set_value("Task").run()
        assert metric_amounts(app) == [20, 20, 0]
        app.selectbox(key="allocation:method").set_value("Provider labels").run()
        assert metric_amounts(app) == [20, 0, 20]
        app.session_state["allocation:details"] = True
        app.run()
        assert not app.exception
        ledger = next(table.value for table in app.dataframe if "source_cost_id" in table.value)
        assert set(ledger["method"]) == {"Provider labels"}
        assert all(value for value in ledger["source_cost_id"])
        assert len(app.get("download_button")) == 2
        database.assert_not_called()
    finally:
        st.cache_data.clear()


def test_department_override_is_session_only_and_does_not_rewrite_provider_labels(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(tmp_path / "none"))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/allocation.py").run()
        app.selectbox(key="allocation:dataset").set_value("Five-department example").run()
        s = example()
        scope = hashlib.sha256(
            json.dumps(
                [
                    s["project"],
                    s["period"],
                    s["source"],
                    sorted(
                        [
                            "example-finance",
                            "example-hr",
                            "example-operations",
                            "example-sales",
                            "example-it",
                        ]
                    ),
                ]
            ).encode()
        ).hexdigest()[:16]
        app.session_state["allocation:departments:" + scope] = {"example-finance": "research"}
        app.run()
        assert not app.exception and not app.error
        assert any("Experiment active" in str(w.value) for w in app.warning)
        primary = app.dataframe[0].value
        assert (
            dict(zip(primary["Department"], primary["Reported cost assigned (USD)"], strict=True))[
                "Finance"
            ]
            == "$8.00"
        )
        app.selectbox(key="allocation:method").set_value("Usage proportions").run()
        primary = app.dataframe[0].value
        assert (
            dict(zip(primary["Department"], primary["Reported cost assigned (USD)"], strict=True))[
                "Research"
            ]
            == "$8.00"
        )
        app.session_state["allocation:assignment-editor"] = True
        app.run()
        assert not app.exception
        assert any("Experiment department" in table.value for table in app.dataframe)
    finally:
        st.cache_data.clear()


def test_local_finance_run_is_visible_before_import_or_provider_charges(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(tmp_path / "none"))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    monkeypatch.setattr(
        "workloads.dashboard.allocation_view.recent_local_usage",
        Mock(return_value=({"errors": []}, example()["usage"][:1])),
    )
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/allocation.py").run()
        assert not app.exception and not app.error
        assert app.selectbox(key="allocation:department").value == "All departments"
        assert app.dataframe[0].value["Department"].tolist() == [
            "Finance",
            "HR",
            "IT",
            "Operations",
            "Sales",
            "Unallocated",
        ]
        assert all(metric.value == "Not available" for metric in app.metric)
        status = app.dataframe[0].value.iloc[0]
        assert status["Department"] == "Finance" and status["Recorded requests"] == "1"
        assert status["Reported cost assigned (USD)"] == "Pending"
        assert "local request(s) not in selected import" in status["What this means"]
        assert status["Cost evidence"] == "0 of 1"
        assert (
            len(app.get("echarts_chart")) == 1
        )  # Requests are shown, never invented zero-cost bars.
    finally:
        st.cache_data.clear()


def test_operations_and_it_stay_pending_until_sync_supplies_matching_charges(
    tmp_path, monkeypatch
):
    snapshot = example()
    for cost in snapshot["costs"]:
        cost["x_Labels"] = {"run_id": "old-unidentified-run"}
    template = snapshot["usage"][0]
    snapshot["usage"] = []
    for index, department in enumerate(
        ["finance", "finance", "operations", "operations", "operations", "it"]
    ):
        row = copy.deepcopy(template)
        metadata = json.loads(row["metadata_json"])
        metadata.update(department=department, run_id=f"actual-run-{index}")
        row.update(
            usage_id=f"request-{index}",
            task_id=f"task-{index}",
            occurred_at="2026-11-16T10:20:00Z",
            input_tokens="164",
            output_tokens="40",
            metadata_json=json.dumps(metadata),
        )
        snapshot["usage"].append(row)
    snapshot["source"] = "Downloaded audit"
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    monkeypatch.setattr(
        "workloads.dashboard.economics_view.settings",
        lambda page: (snapshot["project"], snapshot["period"], []),
    )
    monkeypatch.setattr(
        "workloads.dashboard.economics_data.downloaded_data",
        lambda audits: copy.deepcopy(snapshot),
    )
    monkeypatch.setattr(
        "workloads.dashboard.allocation_view.recent_local_usage",
        Mock(return_value=({"errors": []}, copy.deepcopy(snapshot["usage"]))),
    )

    def fresh_sync(*args, **kwargs):
        for index, row in enumerate(snapshot["usage"]):
            metadata = json.loads(row["metadata_json"])
            for direction, sku, quantity, amount in [
                ("input", "255D-4FF7-8DB3", "164", "1"),
                ("output", "EF3E-6ED9-3CD1", "40", "2"),
            ]:
                snapshot["costs"].append(
                    {
                        **snapshot["costs"][0],
                        "cost_id": f"new-{index}-{direction}",
                        "sku_id": sku,
                        "consumed_quantity": quantity,
                        "effective_cost": amount,
                        "billed_cost": amount,
                        "charge_period_start": "2026-11-16T10:00:00Z",
                        "charge_period_end": "2026-11-16T11:00:00Z",
                        "x_Labels": {
                            "department": metadata["department"],
                            "run_id": metadata["run_id"],
                        },
                    }
                )
        return {
            "project": snapshot["project"],
            "period": snapshot["period"],
            "status": "COMPLETE",
            "errors": [],
            "database": {"usage_ingested": 6, "cost_ingested": 15},
            "finished_at": "2026-11-16T12:00:00Z",
            "report_path": "test-audit.json",
        }

    sync = Mock(side_effect=fresh_sync)
    monkeypatch.setattr("workloads.dashboard.allocation_view.sync_saved_evidence", sync)
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/allocation.py").run()
        assert not app.exception and not app.error
        sync.assert_not_called()  # A page refresh must never run cloud collection.
        table = app.dataframe[0].value.set_index("Department")
        assert table.loc["Operations", "Recorded requests"] == "3"
        assert table.loc["IT", "Recorded requests"] == "1"
        assert table.loc["Operations", "Reported cost assigned (USD)"] == "Pending"
        assert table.loc["Operations", "Cost evidence"] == "0 of 3"
        assert table.loc["IT", "Cost evidence"] == "0 of 1"
        assert "Reported cost assigned by department" not in [item.value for item in app.subheader]
        assert (
            len(app.get("echarts_chart")) == 1
        )  # The graph is request readiness, not zero-dollar bars.
        app.button(key="allocation:sync").click().run()
        assert not app.exception and not app.error
        assert sync.call_count == 1
        table = app.dataframe[0].value.set_index("Department")
        assert table.loc["Operations", "Reported cost assigned (USD)"] == "$9.00"
        assert table.loc["Operations", "Cost evidence"] == "3 of 3"
        assert table.loc["IT", "Reported cost assigned (USD)"] == "$3.00"
        assert table.loc["IT", "Cost evidence"] == "1 of 1"
        assert "Reported cost assigned by department" in [item.value for item in app.subheader]
        assert len(app.get("echarts_chart")) == 1
    finally:
        st.cache_data.clear()
