from decimal import Decimal

from workloads.dashboard.usage_pricing import paired_usage


def test_incomplete_bucket_keeps_all_usage_but_has_no_total_cost_point():
    rows = [
        {"occurred_at": "2026-11-13T21:01:00Z", "input_tokens": 100, "output_tokens": 20},
        {
            "occurred_at": "2026-11-13T16:02:00-05:00",
            "input_tokens": 50,
            "output_tokens": 10,
            "metadata_json": '{"provider_usage":{"thoughts_token_count":5}}',
        },
        {"occurred_at": "2026-11-13T23:01:00Z", "input_tokens": 40, "output_tokens": 0},
    ]
    result = paired_usage(
        rows,
        [{"estimate": Decimal("0.1")}, {"estimate": None}, {"estimate": Decimal("0")}],
        tokens=True,
    )
    assert len(result) == 2
    assert result[0]["Input tokens"] == 150 and result[0]["Output tokens"] == 35
    assert result[0]["Estimated cost"] is None and result[0]["Unpriced records"] == 1
    assert result[1]["Estimated cost"] == 0 and result[1]["Unpriced records"] == 0


def test_provider_buckets_preserve_missing_quantities_and_exact_costs():
    rows = [
        {"charge_period_start": "2026-11-13T01:00:00Z", "consumed_quantity": "1024"},
        {"charge_period_start": "2026-11-14T01:00:00Z", "consumed_quantity": None},
    ]
    result = paired_usage(
        rows, [{"estimate": Decimal("0.000000123456")}, {"estimate": None}], tokens=False
    )
    assert result[0]["Consumed quantity"] == 1024
    assert result[0]["Estimated cost"] == Decimal("0.000000123456")
    assert result[1]["Consumed quantity"] is None and result[1]["Estimated cost"] is None
