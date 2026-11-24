from types import SimpleNamespace
from unittest.mock import Mock

import streamlit as st
from streamlit.testing.v1 import AppTest
from test_dashboard_economics import economics_audit

from sunstone.config import REPO_ROOT
from workloads.dashboard.data_labels import APPLICATION_USAGE, PROVIDER_COST, snapshot_times


def text(app):
    return "\n".join(
        str(item.value)
        for kind in ("markdown", "caption", "warning", "info")
        for item in app.get(kind)
    )


def test_source_dates_do_not_promote_fresh_download_to_fresh_activity():
    snapshot = {
        "usage": [{"occurred_at": "2026-11-16T10:24:00Z"}],
        "costs": [{"ChargePeriodEnd": "2026-11-16T00:00:00Z"}],
        "usage_audit": SimpleNamespace(report={"finished_at": "2026-11-16T11:00:00Z"}),
        "cost_audit": SimpleNamespace(report={"finished_at": "2026-11-16T11:05:00Z"}),
    }
    application = snapshot_times(snapshot, APPLICATION_USAGE)
    provider = snapshot_times(snapshot, PROVIDER_COST)
    assert application["activity_at"].isoformat() == "2026-11-16T10:24:00+00:00"
    assert application["pulled_at"] == "2026-11-16T11:00:00Z"
    assert application["charge_at"] is None
    assert provider["charge_at"].isoformat() == "2026-11-16T00:00:00+00:00"
    assert provider["pulled_at"] == "2026-11-16T11:05:00Z"
    assert provider["activity_at"] is None
    missing = snapshot_times(
        {"usage": [], "costs": [], "loaded_at": "2099-01-01T00:00:00Z"}, PROVIDER_COST
    )
    assert all(
        value is None for value in missing.values()
    )  # Reading the view is not a provider download.
    imported = snapshot_times(
        {
            "usage": [
                {
                    "occurred_at": "2026-11-16T10:00:00Z",
                    "batch_ingested_at": "2026-11-16T12:00:00Z",
                }
            ]
        },
        APPLICATION_USAGE,
    )
    assert imported["pulled_at"].hour == 12 and imported["activity_at"].hour == 10


def test_pages_label_application_provider_estimate_and_monitoring_sources(
    economics_audit, monkeypatch, tmp_path
):
    root, _, _ = economics_audit
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(root))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    monkeypatch.setenv("SUNSTONE_PRICE_DIR", str(tmp_path / "no-prices"))
    database = Mock(side_effect=AssertionError("Labels must not introduce database reads"))
    monkeypatch.setattr("sunstone.db.connection", database)
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        for page, labels in [
            (
                "usage",
                [
                    "Provider-reported usage",
                    "Application usage",
                    "Estimated cost",
                    "Provider operational telemetry",
                ],
            ),
            ("billing", ["Provider-reported cost", "Estimated cost"]),
            ("telemetry", ["Provider operational telemetry"]),
            ("estimates", ["Estimated cost"]),
        ]:
            if page == "billing":
                database.assert_not_called()  # no page before Billing read the database
            app.switch_page(f"app_pages/{page}.py").run()
            app.text_input(key=page + ":project").set_value("project-test").run()
            app.text_input(key=page + ":period").set_value("2026-11").run()
            if page == "billing":
                # The Billing page reads PostgreSQL by default (the only source with AWS);
                # that read is expected. Check the labels on the downloaded audit instead.
                app.sidebar.segmented_control(key="billing:source").set_value(
                    "Downloaded audit"
                ).run()
                database.reset_mock()
            assert not app.exception and not app.error
            visible = text(app)
            for label in labels:
                assert label in visible
            if page == "usage":
                assert (
                    "Latest activity:" in visible
                    and "Latest provider usage period ends:" in visible
                )
            if page == "billing":
                assert "Latest charge period ends:" in visible
                assert "Prices retrieved: Not available" in visible
                assert "Last downloaded/imported:" in visible
        database.assert_not_called()
    finally:
        st.cache_data.clear()


def test_allocation_sections_are_tagged_and_synthetic_records_stay_marked(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(tmp_path / "no-audits"))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    sync = Mock(side_effect=AssertionError("Rendering source labels must not collect cloud data"))
    monkeypatch.setattr("workloads.dashboard.allocation_view.sync_saved_evidence", sync)
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/allocation.py").run()
        app.selectbox(key="allocation:dataset").set_value("Five-department example").run()
        assert not app.exception and not app.error
        visible = text(app)
        assert all(
            label in visible
            for label in (
                "Usage-to-cost reconciliation",
                "Application usage",
                "Provider-reported cost",
            )
        )
        assert (
            "Synthetic learning example; these records are not live application or provider evidence."
            in visible
        )
        assert any(
            warning.proto.title == "Usage recorded; provider cost pending"
            for warning in app.warning
        )
        assert (
            app.dataframe[0]
            .value.set_index("Department")
            .loc["Operations", "Reported cost assigned (USD)"]
            == "Pending"
        )
        sync.assert_not_called()
    finally:
        st.cache_data.clear()
