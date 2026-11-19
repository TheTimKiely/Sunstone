"""Isolated illustrative data for allocation learning; never ingested or billed."""

import json


def example() -> dict:
    sku = "255D-4FF7-8DB3"
    base = {
        "sub_account_id": "allocation-example",
        "billing_currency": "USD",
        "sku_id": sku,
        "service_name": "Vertex AI",
        "charge_period_start": "2026-11-15T12:00:00Z",
        "charge_period_end": "2026-11-15T13:00:00Z",
        "consumed_unit": "count",
        "charge_category": "Usage",
        "region_id": "global",
        "source_filename": "illustrative-allocation-example",
        "source_sha256": "not-a-provider-export",
    }
    costs = []
    for identity, department, quantity, amount in [
        ("finance", "finance", 400, "8"),
        ("hr", "hr", 200, "4"),
        ("shared", None, 400, "8"),
    ]:
        labels = {"workload": "document-triage"}
        if department:
            labels.update(department=department, run_id="example-" + identity)
        costs.append(
            {
                **base,
                "cost_id": "example-charge-" + identity,
                "consumed_quantity": str(quantity),
                "effective_cost": amount,
                "billed_cost": amount,
                "x_Labels": [{"Key": key, "Value": value} for key, value in labels.items()],
            }
        )
    usage = []
    for department, quantity in [
        ("finance", 400),
        ("hr", 200),
        ("operations", 150),
        ("sales", 150),
        ("it", 100),
    ]:
        usage.append(
            {
                "usage_id": "example-usage-" + department,
                "task_id": "example-task-" + department,
                "workload_id": "WL-GCP-DOCUMENT-TRIAGE-01",
                "provider": "gcp",
                "model_id": "gemini-3.5-flash-lite",
                "operation_name": "generate_content",
                "occurred_at": "2026-11-15T12:10:00Z",
                "input_tokens": str(quantity),
                "output_tokens": "0",
                "metadata_json": json.dumps(
                    {
                        "sunstone_project_id": "allocation-example",
                        "department": department,
                        "run_id": "example-" + department,
                        "vertex_location": "global",
                    }
                ),
            }
        )
    return {
        "costs": costs,
        "usage": usage,
        "project": "allocation-example",
        "period": "2026-11",
        "source": "Synthetic learning example",
    }
