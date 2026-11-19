"""Presentation calculations for the department allocation overview."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from sunstone.allocation import LEVELS, canonical, object_value, precise, provider_labels
from sunstone.pricing import timestamp
from workloads.dashboard.economics_data import total


def configured_departments() -> list[str]:
    """A department roster supplies names, never synthetic usage or charges."""
    path = Path(__file__).resolve().parents[2] / "sunstone/config/departments.json"
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise ValueError("Department configuration must be a list of nonempty IDs")
    return sorted({str(canonical(value, "department")) for value in values})


def money(value: Decimal | None, currency: str) -> str:
    """Ordinary currency with at least two decimals; retain sub-cent amounts."""
    if value is None:
        return "Not available"
    whole, _, fraction = format(abs(value), ",f").partition(".")
    fraction = fraction.rstrip("0").ljust(2, "0")
    prefix = "$" if currency == "USD" else currency + " "
    return ("-" if value < 0 else "") + prefix + whole + "." + fraction


def destination_name(value: str) -> str:
    return (
        value.upper()
        if value in ("hr", "it")
        else value.replace("_", " ").replace("-", " ").title()
    )


def identities(rows: list[dict], level: str = "Department") -> dict[str, dict[str, dict]]:
    result: dict[str, dict[str, dict]] = {}
    field = LEVELS[level]
    for row in rows:
        metadata = object_value(row.get("metadata") or row.get("metadata_json"))
        value = canonical(
            metadata.get(field)
            or row.get(field)
            or (row.get("workload_id") if field == "workload" else None),
            field,
        )
        if value and row.get("usage_id"):
            result.setdefault(value, {})[row["usage_id"]] = row
    return result


def destinations(costs: list[dict], usage: list[dict], local: list[dict], level: str) -> list[str]:
    field = LEVELS[level]
    labels = {canonical(provider_labels(row).get(field), field) for row in costs}
    roster = set(configured_departments()) if level == "Department" else set()
    return sorted(
        roster
        | {value for value in labels if value}
        | identities(usage, level).keys()
        | identities(local, level).keys()
    )


def allocation_rows(
    result: dict,
    usage: list[dict],
    local: list[dict],
    targets: list[str],
    level: str,
    reconciliation: list[dict] | None = None,
) -> list[dict]:
    observed, recent = identities(usage, level), identities(local, level)
    known = result["source_records"] > result["missing_amounts"]
    linked = {
        row["destination"]
        for row in result["ledger"]
        if row["destination"] is not None and row["amount"] is not None
    }
    rows = []
    for target in targets:
        requests = observed.get(target, {}).keys() | recent.get(target, {}).keys()
        evidence = [row for row in reconciliation or [] if row["destination"] == target]
        evidenced = sum(row["state"] == "EVIDENCED" for row in evidence)
        pending = len(requests) - evidenced
        if target in linked:
            status = (
                "Provider cost assigned"
                if not pending
                else "Partial evidence; more requests still await cost evidence"
            )
        elif requests:
            status = (
                "Awaiting provider charges"
                if evidence and all(row["state"] == "PROVIDER_BEHIND" for row in evidence)
                else "No matching provider cost evidence"
            )
        else:
            status = "No requests recorded in this project/month"
        missing = len(recent.get(target, {}).keys() - observed.get(target, {}).keys())
        if missing:
            status += f"; {missing} local request(s) not in selected import"
        rows.append(
            {
                "destination": target,
                level: destination_name(target),
                "cost": result["destinations"].get(target) if known and target in linked else None,
                "Recorded requests": len(requests),
                "Cost evidenced": evidenced,
                "Pending requests": pending,
                "partial": target in linked and pending > 0,
                "Status": status,
            }
        )
    rows.append(
        {
            "destination": None,
            level: "Unallocated",
            "cost": result["unallocated"] if known else None,
            "Recorded requests": None,
            "Cost evidenced": None,
            "Pending requests": None,
            "partial": False,
            "Status": "Available provider cost with no department assigned"
            if known
            else "No provider cost available yet",
        }
    )
    return rows


def cost_label(row: dict, currency: str) -> str:
    if row["cost"] is None:
        return "Pending" if row["Recorded requests"] else "No cost evidence"
    return money(row["cost"], currency) + (" (partial)" if row["partial"] else "")


def freshness(snapshot: dict, requests: list[dict]) -> dict:
    """Keep when evidence was pulled separate from when activity occurred."""
    costs = snapshot["costs"]
    ends = [
        timestamp(value)
        for row in costs
        if (value := row.get("charge_period_end") or row.get("ChargePeriodEnd"))
    ]
    audit = snapshot.get("cost_audit")
    pulled = audit.report.get("finished_at") if audit else None
    if not pulled:
        pulls = [timestamp(value) for row in costs if (value := row.get("batch_ingested_at"))]
        pulled = max(pulls) if pulls else None
    model_ends = [
        row["latest_model_charge_end"]
        for row in requests
        if row["latest_model_charge_end"] is not None
    ]
    return {
        "last_pull": pulled,
        "latest_request": max((row["time"] for row in requests), default=None),
        "latest_model_charge_end": max(model_ends, default=None),
        "latest_provider_charge_end": max(ends, default=None),
    }


@precise
def unallocated_percentage(result: dict) -> Decimal | None:
    """Gross exposure avoids credits canceling charges in a coverage percentage."""
    sources = {row["source_cost_id"]: row["source_amount"] for row in result["ledger"]}
    denominator = sum((abs(value) for value in sources.values() if value is not None), Decimal(0))
    numerator = sum(
        (
            abs(row["amount"])
            for row in result["ledger"]
            if row["destination"] is None and row["amount"] is not None
        ),
        Decimal(0),
    )
    return numerator / denominator * 100 if denominator else None


def destination_series(ledger: list[dict], targets: list[str], factor: int) -> list[dict]:
    """Keep unknown amounts as gaps and retain the unallocated series unconditionally."""
    grouped: dict[str, dict[str | None, list]] = {}
    present = {row["destination"] for row in ledger}
    for row in ledger:
        day = timestamp(row["time"]).date().isoformat()
        grouped.setdefault(day, {}).setdefault(row["destination"], []).append(row["amount"])
    result = []
    for day, groups in sorted(grouped.items()):
        point: dict = {"Date": day}
        for target in [*targets, None]:
            values = groups.get(target, [])
            value = (
                (total(values) if all(value is not None for value in values) else None)
                if values
                else (Decimal(0) if target in present or target is None else None)
            )
            point[target or "Unallocated"] = float(value * factor) if value is not None else None
        result.append(point)
    return result
