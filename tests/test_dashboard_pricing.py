from uuid import uuid4

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest
from test_dashboard_economics import economics_audit
from test_pricing import SKU, rate

from sunstone.config import REPO_ROOT
from sunstone.pricing import save_catalog


def test_estimates_import_without_helpers_in_a_cached_economics_view(monkeypatch):
    """A long-running Streamlit process may still hold the older page module."""
    import importlib

    from workloads.dashboard import economics_view, presentation, pricing_view

    for name in ("amount", "chart", "compact_number", "frame", "kpis", "when"):
        monkeypatch.delattr(economics_view, name)
    reloaded = importlib.reload(pricing_view)
    assert reloaded.compact_number is presentation.compact_number
    assert callable(reloaded.estimates_panel)


def test_estimate_charts_calculate_on_demand_and_do_not_change_reported_costs(
    economics_audit, monkeypatch, tmp_path
):
    from workloads.dashboard.pricing_view import catalog_data

    root, _, _ = economics_audit
    # The Billing page starts on PostgreSQL; give it no imported charges instead of a database.
    monkeypatch.setattr(
        "workloads.dashboard.economics_data.read_postgres",
        lambda *args: {"source": "PostgreSQL imports", "costs": [], "usage": []},
    )
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(root))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("SUNSTONE_PRICE_DIR", str(tmp_path / "prices"))
    monkeypatch.setattr(
        "sunstone.estimates.token_bindings",
        lambda: {
            "test-model": {
                "input_sku": SKU,
                "output_sku": "EF3E-6ED9-3CD1",
                "operation": "generate_content",
                "location": "global",
                "basis": "Test text",
            }
        },
    )
    # The fixture's request deliberately has no operation; use a verified mapping matching that fixture.
    from sunstone.estimates import token_bindings

    mapping = token_bindings()
    mapping["test-model"]["operation"] = ""
    monkeypatch.setattr("sunstone.estimates.token_bindings", lambda: mapping)
    catalog = {
        "catalog_id": str(uuid4()),
        "project": "project-test",
        "period": "2026-11",
        "currency": "USD",
        "retrieved_at": "2026-11-14T00:00:00Z",
        "status": "COMPLETE",
        "rates": [rate(), rate("EF3E-6ED9-3CD1", 2500)],
        "missing": [],
        "errors": [],
    }
    save_catalog(catalog, tmp_path / "prices")
    captured = {}
    render = st.echarts_chart

    def record_chart(options, **kwargs):
        captured[kwargs.get("key")] = options
        return render(options, **kwargs)

    monkeypatch.setattr(st, "echarts_chart", record_chart)
    st.cache_data.clear()
    try:
        app = AppTest.from_file(
            str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
        ).run()
        app.switch_page("app_pages/estimates.py").run()
        app.text_input(key="estimates:project").set_value("project-test").run()
        app.text_input(key="estimates:period").set_value("2026-11").run()
        assert not app.exception and not app.error
        assert len(app.get("echarts_chart")) == 2
        assert next(m for m in app.metric if m.label == "Priced records").value == "1 / 1"
        app.session_state["estimates:price-details"] = True
        app.run()
        assert any("Exact known total: USD 0.0001367" in str(m.value) for m in app.markdown)
        assert any("price_version_id" in table.value.columns for table in app.dataframe)
        # Switch to provider usage: fixture SKU is not in catalog, never plot a zero.
        app.segmented_control(key="estimates:scope").set_value("Provider usage").run()
        assert not app.get("echarts_chart")
        assert next(m for m in app.metric if m.label == "Known estimate").value == "Not available"
        # Usage now pairs its measured tokens with the estimate, not another standalone cost graph.
        app.switch_page("app_pages/usage.py").run()
        app.text_input(key="usage:project").set_value("project-test").run()
        app.text_input(key="usage:period").set_value("2026-11").run()
        assert not app.exception and not app.error
        overlay = captured["usage:tokens"]
        assert overlay["useUTC"] is True and overlay["xAxis"]["type"] == "time"
        assert [axis["name"] for axis in overlay["yAxis"]] == ["Tokens", "micro-USD"]
        assert [series["yAxisIndex"] for series in overlay["series"]] == [0, 0, 1]
        assert overlay["series"][-1]["name"] == "Estimated cost"
        assert overlay["series"][-1]["connectNulls"] is False
        assert overlay["dataset"]["source"].iloc[0]["Estimated cost"] == 136.7
        assert "usage:estimate-daily" not in captured
        app.switch_page("app_pages/billing.py").run()
        app.text_input(key="billing:project").set_value("project-test").run()
        app.text_input(key="billing:period").set_value("2026-11").run()
        # The Billing page starts on PostgreSQL; this test reads the downloaded audit.
        app.sidebar.segmented_control(key="billing:source").set_value("Downloaded audit").run()
        assert any(
            "USD 0.01234567890123456789" in table.value.get("Billed cost", []).tolist()
            for table in app.dataframe
            if "Billed cost" in table.value
        )
    finally:
        st.cache_data.clear()
