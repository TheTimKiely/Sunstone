import copy
import json
from decimal import Decimal

from sunstone.allocation import allocate, reconcile_requests
from workloads.dashboard.allocation_example import example
from workloads.dashboard.allocation_data import allocation_rows, cost_label, freshness


def single_request():
    snapshot = example()
    snapshot["costs"] = snapshot["costs"][:1]
    snapshot["usage"] = snapshot["usage"][:1]
    return snapshot


def evaluate(snapshot, method="Provider labels", local=None):
    result = allocate(snapshot["costs"], snapshot["usage"], method=method)
    return result, reconcile_requests(snapshot["costs"], snapshot["usage"], local or [], result)


def test_recent_department_activity_after_provider_window_is_pending_not_zero():
    snapshot = single_request()
    snapshot["usage"][0]["occurred_at"] = "2026-11-16T10:20:00Z"
    result, evidence = evaluate(snapshot)
    assert evidence[0]["state"] == "PROVIDER_BEHIND"
    assert evidence[0]["latest_model_charge_end"].isoformat() == "2026-11-15T13:00:00+00:00"
    # Old Finance charges can be assigned, while its new request is still pending.
    rows = allocation_rows(
        result, snapshot["usage"], [], ["finance", "it"], "Department", evidence
    )
    assert rows[0]["cost"] == 8 and rows[0]["partial"]
    assert cost_label(rows[0], "USD") == "$8.00 (partial)"
    assert rows[0]["Cost evidenced"] == 0 and rows[0]["Pending requests"] == 1
    assert rows[1]["cost"] is None and cost_label(rows[1], "USD") == "No cost evidence"


def test_no_matching_charge_is_unknown_and_genuine_zero_needs_source_evidence():
    snapshot = single_request()
    snapshot["costs"][0]["x_Labels"] = {"department": "other"}
    result, evidence = evaluate(snapshot)
    rows = allocation_rows(result, snapshot["usage"], [], ["finance"], "Department", evidence)
    assert evidence[0]["state"] == "UNMATCHED"
    assert rows[0]["cost"] is None and cost_label(rows[0], "USD") == "Pending"
    snapshot = single_request()
    snapshot["costs"][0]["effective_cost"] = "0"
    result, evidence = evaluate(snapshot)
    rows = allocation_rows(result, snapshot["usage"], [], ["finance"], "Department", evidence)
    assert evidence[0]["state"] == "EVIDENCED"
    assert rows[0]["cost"] == Decimal(0) and cost_label(rows[0], "USD") == "$0.00"


def test_required_input_and_output_meters_do_not_claim_complete_coverage_early():
    snapshot = single_request()
    snapshot["usage"][0]["output_tokens"] = "50"
    _, evidence = evaluate(snapshot)
    assert evidence[0]["state"] == "PARTIAL"
    output = {
        **snapshot["costs"][0],
        "cost_id": "output-charge",
        "sku_id": "EF3E-6ED9-3CD1",
        "consumed_quantity": "50",
    }
    snapshot["costs"].append(output)
    _, evidence = evaluate(snapshot)
    assert evidence[0]["state"] == "EVIDENCED"
    assert len(evidence[0]["source_cost_ids"]) == 2


def test_department_aggregate_and_wrong_run_are_not_request_reconciliation():
    snapshot = single_request()
    snapshot["costs"][0]["x_Labels"] = {"department": "finance"}
    result, evidence = evaluate(snapshot)
    assert result["allocated"] == 8 and evidence[0]["state"] == "UNMATCHED"
    snapshot["costs"][0]["x_Labels"]["run_id"] = "wrong-run"
    _, evidence = evaluate(snapshot)
    assert evidence[0]["state"] == "UNMATCHED"


def test_proportions_use_actual_ledger_links_and_require_imported_telemetry():
    snapshot = example()
    result, evidence = evaluate(snapshot, "Usage proportions", copy.deepcopy(snapshot["usage"]))
    assert len(evidence) == 5 and all(row["state"] == "EVIDENCED" for row in evidence)
    assert all(row["source_cost_ids"] for row in evidence)
    local = snapshot["usage"]
    snapshot["usage"] = []
    _, evidence = evaluate(snapshot, "Usage proportions", local)
    assert all(row["state"] == "NOT_IMPORTED" for row in evidence)


def test_project_time_and_unknown_measurements_prevent_false_matches():
    snapshot = single_request()
    snapshot["costs"][0]["sub_account_id"] = "another-project"
    _, evidence = evaluate(snapshot)
    assert not evidence[0]["source_cost_ids"] and evidence[0]["state"] != "EVIDENCED"
    snapshot = single_request()
    snapshot["usage"][0]["input_tokens"] = None
    _, evidence = evaluate(snapshot)
    assert evidence[0]["state"] == "INCOMPLETE_USAGE"
    snapshot = single_request()
    snapshot["usage"][0]["occurred_at"] = "2026-11-15T13:00:00Z"
    _, evidence = evaluate(snapshot)
    assert not evidence[0]["source_cost_ids"]


def test_pull_timestamp_is_not_the_provider_activity_boundary():
    snapshot = single_request()
    snapshot["costs"][0]["batch_ingested_at"] = "2026-11-16T14:00:00Z"
    _, evidence = evaluate(snapshot)
    times = freshness(snapshot, evidence)
    assert times["last_pull"].isoformat() == "2026-11-16T14:00:00+00:00"
    assert times["latest_model_charge_end"].isoformat() == "2026-11-15T13:00:00+00:00"
    assert times["latest_request"].isoformat() == "2026-11-15T12:10:00+00:00"
