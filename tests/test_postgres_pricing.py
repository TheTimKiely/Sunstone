import os
from uuid import uuid4

import pytest
from focus_fixtures import cost_row, write_csv
from test_postgres_provenance import database_settings, initialized_settings, psycopg
from test_pricing import rate

from sunstone.pricing import read_catalog, save_catalog, store_catalog
from sunstone.provider_billing import ingest_focus

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"), reason="Requires disposable PostgreSQL"
)


def test_prices_are_idempotent_versioned_and_do_not_change_financial_facts(
    initialized_settings, tmp_path, monkeypatch
):
    from contextlib import contextmanager

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    monkeypatch.setattr("sunstone.db.connection", connect)
    catalog = {
        "catalog_id": str(uuid4()),
        "project": "p",
        "currency": "USD",
        "period": "2026-11",
        "retrieved_at": "2026-11-14T00:00:00Z",
        "rates": [rate()],
    }
    first = save_catalog(catalog, tmp_path)
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_focus(
            conn,
            write_csv(tmp_path / "reported.csv", [cost_row("1.2")]),
            version="1.2",
            source_system="reported",
            snapshot_key="month",
        )
        financial_before = conn.execute(
            "SELECT total_effective_cost FROM sunstone.v_use_case_financial_summary"
        ).fetchall()
        assert store_catalog(conn, first) == 1
        assert store_catalog(conn, first) == 1
        assert conn.execute("SELECT count(*) FROM sunstone.unit_price_version").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sunstone.fact_cost").fetchone()[0] == 1
        catalog["catalog_id"] = str(uuid4())
        catalog["retrieved_at"] = "2026-11-15T00:00:00Z"
        catalog["rates"][0] = {**rate(), "price_version_id": "revision"}
        assert store_catalog(conn, save_catalog(catalog, tmp_path)) == 1
        assert conn.execute("SELECT count(*) FROM sunstone.price_catalog_batch").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM sunstone.unit_price_version").fetchone()[0] == 2
        assert (
            conn.execute(
                "SELECT total_effective_cost FROM sunstone.v_use_case_financial_summary"
            ).fetchall()
            == financial_before
        )
        bad = save_catalog({**catalog, "period": "2026-12"}, tmp_path / "changed")
        with pytest.raises(ValueError, match="different price evidence"):
            store_catalog(conn, bad)
    assert read_catalog("p", "2026-11")["catalog_id"] == catalog["catalog_id"]
