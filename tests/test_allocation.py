import copy
import json
from decimal import Decimal, localcontext

import pytest

from sunstone.allocation import allocate
from workloads.dashboard.allocation_example import example


def check_conservation(result):
    with localcontext() as context:
        context.prec = 128
        assert result["allocated"] + result["unallocated"] == result["source_total"]
        by_source = {}
        for row in result["ledger"]:
            by_source.setdefault(row["source_cost_id"], []).append(row)
        for rows in by_source.values():
            if rows[0]["source_amount"] is not None:
                assert sum((row["amount"] for row in rows), Decimal(0)) == rows[0]["source_amount"]


def test_two_methods_are_alternatives_with_exact_remainders_and_no_mutation():
    snapshot = example()
    original = copy.deepcopy(snapshot)
    direct = allocate(snapshot["costs"], snapshot["usage"], method="Provider labels")
    proportional = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert direct["destinations"] == {"finance": Decimal(8), "hr": Decimal(4), None: Decimal(8)}
    assert proportional["destinations"] == {
        "finance": Decimal(8),
        "hr": Decimal(4),
        "operations": Decimal(3),
        "sales": Decimal(3),
        "it": Decimal(2),
        None: Decimal(0),
    }
    assert snapshot == original
    for result in (direct, proportional):
        check_conservation(result)
        assert result["version"] and result["input_hash"]
        assert all(
            row["source_cost_id"] and row["method"] and row["reason"] for row in result["ledger"]
        )


def test_missing_usage_and_department_do_not_get_normalized_away():
    snapshot = example()
    snapshot["usage"] = snapshot["usage"][:2]
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert result["allocated"] == 12 and result["unallocated"] == 8
    unknown = copy.deepcopy(snapshot["usage"][0])
    unknown["metadata_json"] = json.dumps(
        {"sunstone_project_id": "allocation-example", "vertex_location": "global"}
    )
    result = allocate(snapshot["costs"], [unknown], method="Usage proportions")
    assert result["allocated"] == 0 and result["unallocated"] == 20
    result = allocate(
        snapshot["costs"], snapshot["usage"], method="Usage proportions", normalize=True
    )
    assert result["allocated"] == 20 and result["unallocated"] == 0
    assert result["normalize"] is True
    check_conservation(result)


def test_signed_credits_rounding_and_source_precision_are_preserved():
    snapshot = example()
    snapshot["costs"] = snapshot["costs"][-1:]
    snapshot["costs"][0].update(
        effective_cost="-0.012345678901234567890123456789", consumed_quantity="1000"
    )
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    check_conservation(result)
    assert result["source_total"] == Decimal("-0.012345678901234567890123456789")
    assert all(row["amount"] <= 0 for row in result["ledger"])


def test_replicas_are_deduplicated_and_conflicting_evidence_is_rejected():
    snapshot = example()
    usage = snapshot["usage"]
    result = allocate(snapshot["costs"], usage + copy.deepcopy(usage), method="Usage proportions")
    assert result["usage_records"] == 5 and result["allocated"] == 20
    with pytest.raises(ValueError, match="Conflicting usage"):
        allocate(
            snapshot["costs"],
            usage + [{**usage[0], "input_tokens": "1"}],
            method="Usage proportions",
        )
    with pytest.raises(ValueError, match="source cost ID"):
        allocate(snapshot["costs"] * 2, usage, method="Provider labels")


@pytest.mark.parametrize(
    "change", [{"sunstone_project_id": "other-project"}, {"vertex_location": "other-region"}]
)
def test_usage_cannot_leak_across_project_or_location(change):
    snapshot = example()
    for row in snapshot["usage"]:
        metadata = json.loads(row["metadata_json"])
        metadata.update(change)
        row["metadata_json"] = json.dumps(metadata)
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert result["allocated"] == 0 and result["unallocated"] == 20


def test_overcoverage_and_unmapped_services_stay_unallocated_without_explicit_proxy():
    snapshot = example()
    for row in snapshot["usage"]:
        row["input_tokens"] = "1000"
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert result["allocated"] == 0
    assert any("exceeds" in row["reason"] for row in result["ledger"])
    for row in snapshot["costs"]:
        row["sku_id"] = "storage-meter"
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert result["unallocated"] == 20
    proxy = allocate(
        snapshot["costs"], snapshot["usage"], method="Usage proportions", driver="requests"
    )
    assert proxy["destinations"]["finance"] == 4
    assert proxy["allocated"] == 20 and proxy["normalize"]


def test_exported_label_formats_and_levels_never_duplicate_hierarchy():
    snapshot = example()
    row = snapshot["costs"][0]
    labels = row.pop("x_Labels")
    row["source_payload"] = {"x_Labels": json.dumps(labels)}
    for level in ("Department", "Workload", "Run", "Task"):
        result = allocate([row], snapshot["usage"], method="Provider labels", level=level)
        check_conservation(result)
        assert result["source_total"] == 8
    assert (
        allocate([row], snapshot["usage"], method="Provider labels", level="Task")["unallocated"]
        == 8
    )


def test_currency_filter_and_half_open_intervals_are_explicit():
    snapshot = example()
    for row in snapshot["usage"]:
        row["occurred_at"] = "2026-11-15T13:00:00Z"
    result = allocate(snapshot["costs"], snapshot["usage"], method="Usage proportions")
    assert result["allocated"] == 0
    assert (
        allocate(snapshot["costs"], [], method="Provider labels", currency="EUR")["source_total"]
        == 0
    )


def test_overlapping_pools_and_missing_source_amounts_are_explicit():
    snapshot = example()
    a = snapshot["costs"][0]
    duplicate = {**a, "cost_id": "overlap", "resource_id": "another-resource"}
    result = allocate([a, duplicate], snapshot["usage"], method="Usage proportions")
    assert result["allocated"] == 0 and result["unallocated"] == 16
    assert all("Overlapping" in row["reason"] for row in result["ledger"])
    result = allocate([{**a, "effective_cost": None}], snapshot["usage"], method="Provider labels")
    assert result["missing_amounts"] == 1
    assert result["ledger"][0]["amount"] is None


def test_input_and_output_charges_use_their_own_meter_and_thinking_tokens():
    snapshot = example()
    cost = copy.deepcopy(snapshot["costs"][0])
    cost.update(sku_id="EF3E-6ED9-3CD1", consumed_quantity="50", effective_cost="5")
    usage = snapshot["usage"][0]
    usage["output_tokens"] = "40"
    metadata = json.loads(usage["metadata_json"])
    metadata["provider_usage"] = {"thoughts_token_count": 10}
    usage["metadata_json"] = json.dumps(metadata)
    result = allocate([cost], [usage], method="Usage proportions")
    assert result["destinations"]["finance"] == 5 and result["unallocated"] == 0
    check_conservation(result)
