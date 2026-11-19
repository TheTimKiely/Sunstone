import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from sunstone.pricing import (
    normalize,
    retrieve,
    save_catalog,
    load_catalog,
    monthly_windows,
    timestamp,
)
from sunstone.estimates import quote, token_estimates, provider_estimates

SKU = "255D-4FF7-8DB3"
SERVICE = "C7E2-9256-1C43"


def source_sku(sku=SKU, nanos=300):
    return {
        "skuId": sku,
        "name": f"services/{SERVICE}/skus/{sku}",
        "description": "Test text token price",
        "category": {"usageType": "OnDemand", "serviceDisplayName": "Vertex AI"},
        "serviceRegions": ["global"],
        "pricingInfo": [
            {
                "effectiveTime": "2026-11-01T00:00:00Z",
                "pricingExpression": {
                    "usageUnit": "count",
                    "baseUnit": "count",
                    "baseUnitConversionFactor": 1,
                    "tieredRates": [
                        {
                            "startUsageAmount": 0,
                            "unitPrice": {"currencyCode": "USD", "units": "0", "nanos": nanos},
                        }
                    ],
                },
            }
        ],
    }


def rate(sku=SKU, nanos=300):
    return normalize(
        source_sku(sku, nanos),
        timestamp("2026-11-01T00:00:00Z"),
        timestamp("2026-12-01T00:00:00Z"),
        "USD",
        "catalog",
    )[0]


def test_decimal_money_date_boundaries_and_unit_conversion():
    r = rate()
    assert quote([r], SKU, "2026-11-13T00:00:00Z", 164, "tokens", "USD")["estimate"] == Decimal(
        "0.0000492"
    )
    assert quote([r], SKU, r["valid_to"], 164, "tokens", "USD")["estimate"] is None
    assert quote([r], SKU, "2026-11-13T00:00:00Z", 164, "tokens", "EUR")["estimate"] is None
    r.update(base_unit="By", factor="1073741824", tiers=[{"start": "0", "price": "0.02"}])
    assert quote([r], SKU, "2026-11-13T00:00:00Z", 1073741824, "bytes", "USD")[
        "estimate"
    ] == Decimal("0.02")


@pytest.mark.parametrize(
    "change,reason",
    [
        (
            {"tiers": [{"start": "0", "price": "0"}, {"start": "100", "price": "1"}]},
            "Tiered price",
        ),
        ({"base_unit": "s"}, "Unit does not match"),
    ],
)
def test_unsupported_meter_semantics_never_produce_zero(change, reason):
    r = {**rate(), **change}
    result = quote([r], SKU, "2026-11-13T00:00:00Z", 10, "tokens", "USD")
    assert result["estimate"] is None and reason in result["status"]


def test_ambiguous_prices_and_partial_intervals_are_not_silently_priced():
    r = rate()
    assert (
        quote([r, r], SKU, "2026-11-13T00:00:00Z", 10, "tokens", "USD")["status"]
        == "Ambiguous price"
    )
    assert (
        quote([r], SKU, "2026-11-30T23:00:00Z", 10, "tokens", "USD", "2026-12-01T01:00:00Z")[
            "estimate"
        ]
        is None
    )
    assert quote([r], SKU, "2026-11-13T00:00:00Z", None, "tokens", "USD")["estimate"] is None
    assert quote([r], SKU, "2026-11-13T00:00:00Z", 0, "tokens", "USD")["estimate"] == 0


def test_model_estimate_requires_two_meters_preserves_identity_and_prices():
    output = "EF3E-6ED9-3CD1"
    catalog = {"rates": [rate(), rate(output, 2500)]}
    row = {
        "usage_id": "u1",
        "provider": "gcp",
        "model_id": "model",
        "operation_name": "generate_content",
        "occurred_at": "2026-11-13T00:00:00Z",
        "input_tokens": 100000,
        "output_tokens": 20000,
        "metadata_json": '{"run_id":"run-1"}',
    }
    bindings = {
        "model": {
            "input_sku": SKU,
            "output_sku": output,
            "operation": "generate_content",
            "location": "global",
            "basis": "Test",
        }
    }
    result = token_estimates([row], catalog, bindings=bindings)[0]
    assert result["estimate"] == Decimal("0.08")
    assert result["run_id"] == "run-1" and len(result["components"]) == 2
    assert all(c["price_version_id"] for c in result["components"])
    assert (
        token_estimates([{**row, "output_tokens": None}], catalog, bindings=bindings)[0][
            "estimate"
        ]
        is None
    )
    assert (
        token_estimates(
            [{**row, "metadata_json": '{"cached_content_token_count":5}'}],
            catalog,
            bindings=bindings,
        )[0]["estimate"]
        is None
    )
    assert (
        token_estimates(
            [{**row, "metadata_json": '{"provider_usage":{"cached_content_token_count":5}}'}],
            catalog,
            bindings=bindings,
        )[0]["estimate"]
        is None
    )
    thinking = token_estimates(
        [{**row, "metadata_json": '{"provider_usage":{"thoughts_token_count":100}}'}],
        catalog,
        bindings=bindings,
    )[0]
    assert thinking["estimate"] == Decimal("0.08025")
    assert thinking["components"][1]["quantity"] == 20100
    assert (
        token_estimates([{**row, "model_id": "unknown"}], catalog, bindings=bindings)[0][
            "estimate"
        ]
        is None
    )


def test_changed_prices_use_usage_timestamp_and_provider_estimates_do_not_mutate_costs():
    old = rate()
    old["valid_to"] = "2026-11-15T00:00:00Z"
    new = {**rate(nanos=600), "valid_from": old["valid_to"], "price_version_id": "new"}
    row = {
        "cost_id": "c1",
        "sku_id": SKU,
        "billing_currency": "USD",
        "charge_period_start": "2026-11-15T01:00:00Z",
        "consumed_quantity": 100,
        "consumed_unit": "requests",
        "effective_cost": "0.000001",
    }
    assert provider_estimates([row], {"rates": [old, new]}, "USD")[0]["estimate"] == Decimal(
        "0.00006"
    )
    assert row["effective_cost"] == "0.000001"


def test_pacific_windows_split_utc_month_and_follow_dst():
    windows = list(
        monthly_windows(timestamp("2026-11-01T00:00:00Z"), timestamp("2026-12-01T00:00:00Z"))
    )
    assert len(windows) == 2
    assert windows[0][1] == windows[1][0] == timestamp("2026-11-01T07:00:00Z")


def test_retrieval_paginates_preserves_raw_evidence_and_partial_failures(tmp_path):
    calls = []

    def get(url, params, timeout):
        calls.append(dict(params))
        if not params.get("pageToken"):
            return SimpleNamespace(
                status_code=200, json=lambda: {"skus": [], "nextPageToken": "next"}
            )
        return SimpleNamespace(status_code=200, json=lambda: {"skus": [source_sku()]})

    session = SimpleNamespace(get=get)
    catalog = retrieve(
        "project-test",
        "2026-11",
        {SERVICE: {SKU}},
        session=session,
        now=datetime(2026, 11, 14, tzinfo=timezone.utc),
        emit=lambda x: None,
    )
    assert catalog["status"] == "COMPLETE" and len(calls) == 4
    assert len(catalog["rates"]) == 2 and catalog["rates"][0]["source"] == source_sku()
    path = save_catalog(catalog, tmp_path)
    loaded = load_catalog("project-test", "2026-11", root=tmp_path)
    assert loaded == catalog
    assert load_catalog("another-project", "2026-11", root=tmp_path) == {}
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        load_catalog("project-test", "2026-11", root=tmp_path)
    bad = retrieve(
        "project-test",
        "2026-11",
        {SERVICE: {SKU}},
        session=SimpleNamespace(
            get=lambda *a, **k: SimpleNamespace(
                status_code=403, json=lambda: {"error": {"message": "denied"}}
            )
        ),
        now=datetime(2026, 11, 14, tzinfo=timezone.utc),
        emit=lambda x: None,
    )
    assert bad["status"] == "PARTIAL" and bad["missing"] and bad["errors"] and not bad["rates"]


def test_page_limit_is_not_complete_and_does_not_hide_missing_prices():
    session = SimpleNamespace(
        get=lambda *a, **k: SimpleNamespace(
            status_code=200, json=lambda: {"nextPageToken": "next"}
        )
    )
    catalog = retrieve(
        "p",
        "2026-11",
        {SERVICE: {SKU}},
        session=session,
        max_pages=1,
        now=datetime(2026, 11, 14, tzinfo=timezone.utc),
        emit=lambda x: None,
    )
    assert catalog["status"] == "PARTIAL" and "page limit" in catalog["errors"][0]
