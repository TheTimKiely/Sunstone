"""Auditable, on-demand alternatives for allocating reported provider charges."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left
from collections import defaultdict
from decimal import ROUND_DOWN, Decimal, localcontext
from functools import wraps
from typing import Any

from sunstone.pricing import timestamp, token_bindings

VERSION = "provider-allocation-v1"
LEVELS = {"Department": "department", "Workload": "workload", "Run": "run_id", "Task": "task_id"}
METHODS = ("Provider labels", "Usage proportions")
WORKLOAD_ALIASES = {"document-triage": "wl-gcp-document-triage-01"}


def precise(function):
    @wraps(function)
    def run(*args, **kwargs):
        with localcontext() as context:
            context.prec = 128
            return function(*args, **kwargs)

    return run


def object_value(value) -> dict:
    if value in (None, ""):
        return {}
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, dict):
        raise ValueError("Expected an evidence object")
    return parsed


def number(value) -> Decimal | None:
    if value in (None, ""):
        return None
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Allocation evidence contains a non-finite number")
    return result


def canonical(value, field: str) -> str | None:
    if value in (None, ""):
        return None
    value = str(value).strip().casefold()
    return WORKLOAD_ALIASES.get(value, value) if field == "workload" else value


def provider_labels(row: dict) -> dict:
    raw = object_value(row.get("source_payload"))
    labels = row.get("x_Labels") or raw.get("x_Labels") or row.get("tags") or row.get("Tags") or {}
    labels = json.loads(labels) if isinstance(labels, str) else labels
    result = {}
    entries = (
        labels.items()
        if isinstance(labels, dict)
        else (
            (item.get("Key", item.get("key")), item.get("Value", item.get("value")))
            for item in labels
        )
    )
    for key, value in entries:
        if key is None:
            continue
        if key in result and result[key] != value:
            raise ValueError(f"Conflicting provider label values for {key}")
        result[key] = value
    return result


def usage_evidence(rows: list[dict]) -> list[dict]:
    """Deduplicate replicas, refusing contradictory identities or measurements."""
    result = {}
    for row in rows:
        metadata = object_value(row.get("metadata") or row.get("metadata_json"))
        provider_usage = object_value(metadata.get("provider_usage"))
        identity = row.get("usage_id")
        if not identity:
            raise ValueError("Usage evidence must have a usage_id")
        source = {
            "usage_id": identity,
            "time": timestamp(row["occurred_at"]),
            "provider": row.get("provider"),
            "model": row.get("model_id"),
            "operation": row.get("operation_name"),
            "project": metadata.get("sunstone_project_id")
            or metadata.get("project_id")
            or metadata.get("project"),
            "location": metadata.get("vertex_location") or metadata.get("location"),
            "department": canonical(
                metadata.get("department") or row.get("department"), "department"
            ),
            "workload": canonical(
                row.get("workload_id") or metadata.get("workload_id") or metadata.get("workload"),
                "workload",
            ),
            "run_id": canonical(metadata.get("run_id") or row.get("run_id"), "run_id"),
            "task_id": canonical(
                row.get("task_id") or metadata.get("task_id") or metadata.get("request_id"),
                "task_id",
            ),
            "input": number(row.get("input_tokens")),
            "output": number(row.get("output_tokens")),
            "cached": number(
                provider_usage.get("cached_content_token_count")
                or metadata.get("cached_content_token_count")
            )
            or Decimal(0),
            "thinking": number(provider_usage.get("thoughts_token_count")) or Decimal(0),
            "unsupported": bool(
                metadata.get("batch")
                or provider_usage.get("tool_use_prompt_token_count")
                or provider_usage.get("traffic_type")
                not in (None, "ON_DEMAND", "TRAFFIC_TYPE_UNSPECIFIED")
                or any(
                    item.get("modality") not in (None, "TEXT")
                    for key in ("prompt_tokens_details", "candidates_tokens_details")
                    for item in provider_usage.get(key) or []
                )
            ),
        }
        if identity in result and result[identity] != source:
            raise ValueError(f"Conflicting usage evidence for {identity}")
        result[identity] = source
    return list(result.values())


def _source(row: dict, occurrence: int, field: str) -> dict:
    raw = object_value(row.get("source_payload"))

    def value(lower, upper):
        return row.get(lower, row.get(upper, raw.get(upper)))

    labels = provider_labels(row)
    identity = (
        row.get("cost_id")
        or "download-"
        + hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()[:20]
        + f"-{occurrence}"
    )
    return {
        "source_cost_id": identity,
        "amount": number(
            value(field, {"effective_cost": "EffectiveCost", "billed_cost": "BilledCost"}[field])
        ),
        "currency": value("billing_currency", "BillingCurrency"),
        "project": value("sub_account_id", "SubAccountId"),
        "sku_id": value("sku_id", "SkuId"),
        "service": value("service_name", "ServiceName"),
        "start": timestamp(value("charge_period_start", "ChargePeriodStart")),
        "end": timestamp(value("charge_period_end", "ChargePeriodEnd")),
        "quantity": number(value("consumed_quantity", "ConsumedQuantity")),
        "unit": value("consumed_unit", "ConsumedUnit"),
        "category": value("charge_category", "ChargeCategory"),
        "class": value("charge_class", "ChargeClass"),
        "region": labels.get("goog-vertex-api-location") or value("region_id", "RegionId"),
        "resource": value("resource_id", "ResourceId"),
        "account": value("billing_account_id", "BillingAccountId"),
        "labels": labels,
        "source_filename": row.get("source_filename"),
        "source_sha256": row.get("source_sha256"),
        "ingestion_batch_id": str(row.get("ingestion_batch_id") or ""),
    }


@precise
def allocate(
    costs: list[dict],
    usage: list[dict],
    *,
    method: str,
    level: str = "Department",
    currency: str = "USD",
    field: str = "effective_cost",
    driver: str = "tokens",
    normalize: bool = False,
    bindings: dict | None = None,
) -> dict:
    """Preserve each source amount: attributed destinations plus signed remainder.

    Token coverage uses provider quantity as denominator. Full normalization and
    request-count proxies are explicit experimental policies, never direct facts.
    Label partitions are pooled for proportions so usage is not counted again for
    each separately labelled billing line. Source-line conservation still holds.
    """
    if (
        method not in METHODS
        or level not in LEVELS
        or field not in ("effective_cost", "billed_cost")
        or driver not in ("tokens", "requests")
    ):
        raise ValueError("Unknown allocation methodology, level, cost basis or driver")
    evidence = usage_evidence(usage)
    bindings = token_bindings() if bindings is None else bindings
    sources = [
        _source(row, index, field)
        for index, row in enumerate(costs, 1)
        if (row.get("billing_currency") or row.get("BillingCurrency")) == currency
    ]
    if len({row["source_cost_id"] for row in sources}) != len(sources):
        raise ValueError("A source cost ID occurs more than once")
    for source in sources:
        if source["end"] < source["start"]:
            raise ValueError("Provider charge interval ends before it starts")
    by_project = defaultdict(list)
    for row in evidence:
        by_project[row["project"]].append(row)
    for rows in by_project.values():
        rows.sort(key=lambda row: (row["time"], row["usage_id"]))
    times = {project: [row["time"] for row in rows] for project, rows in by_project.items()}
    pools = defaultdict(list)
    for source in sources:
        key = tuple(
            source[name]
            for name in (
                "project",
                "account",
                "sku_id",
                "start",
                "end",
                "region",
                "resource",
                "category",
                "class",
                "unit",
            )
        )
        pools[key].append(source)
    # The same observed tokens cannot establish coverage of overlapping pools.
    overlapping = set()
    if method == "Usage proportions" and driver == "tokens":
        token_skus = {
            binding[direction + "_sku"]
            for binding in bindings.values()
            for direction in ("input", "output")
        }
        intervals = defaultdict(list)
        for key, rows in pools.items():
            source = rows[0]
            if source["sku_id"] not in token_skus:
                continue
            intervals[
                (source["project"], source["sku_id"], source["region"], source["category"])
            ].append((source["start"], source["end"], key))
        for entries in intervals.values():
            entries.sort(key=lambda item: item[0])
            for index, (_start, end, key) in enumerate(entries):
                for other_start, _other_end, other_key in entries[index + 1 :]:
                    if other_start >= end:
                        break
                    overlapping.update([key, other_key])
    ledger: list[dict[str, Any]] = []
    for key, rows in pools.items():
        source = rows[0]
        weights = defaultdict(Decimal)
        contributors = defaultdict(list)
        reason = "No matching usage"
        denominator = Decimal(0)
        matched_units = Decimal(0)
        if method == "Usage proportions":
            available = by_project.get(source["project"], [])
            clock = times.get(source["project"], [])
            candidates = available[
                bisect_left(clock, source["start"]) : bisect_left(clock, source["end"])
            ]
            specifications = [
                (model, binding, direction)
                for model, binding in bindings.items()
                for direction in ("input", "output")
                if binding[direction + "_sku"] == source["sku_id"]
            ]
            for item in candidates:
                if item["provider"] != "gcp" or not source["project"]:
                    continue
                if source["region"] and item["location"] != source["region"]:
                    continue
                weight = None
                if driver == "requests":
                    weight = Decimal(1)
                elif (
                    str(source["unit"]).lower()
                    in ("count", "requests", "request", "tokens", "token")
                    and source["category"] == "Usage"
                ):
                    for model, binding, direction in specifications:
                        if (
                            item["model"] == model
                            and item["operation"] == binding["operation"]
                            and not item["unsupported"]
                            and item["location"] == binding["location"]
                        ):
                            count = item[direction]
                            if count is not None:
                                weight = (
                                    count - item["cached"]
                                    if direction == "input"
                                    else count + item["thinking"]
                                )
                if weight is None or weight < 0:
                    continue
                matched_units += weight
                target = item[LEVELS[level]]
                weights[target] += weight
                contributors[target].append(
                    {
                        "usage_id": item["usage_id"],
                        "weight": str(weight),
                        "time": item["time"].isoformat(),
                    }
                )
            quantities = [row["quantity"] for row in rows]
            if driver == "requests" or normalize:
                denominator = matched_units
                reason = (
                    "Observed-usage normalization (assumed full pool)"
                    if driver == "tokens"
                    else "Request count proxy (assumed full pool)"
                )
            elif any(value is None or value < 0 for value in quantities):
                reason = "Provider quantity unavailable or negative"
            elif key in overlapping:
                reason = "Overlapping provider pools; usage coverage ambiguous"
            else:
                denominator = sum(quantities, Decimal(0))
                reason = "Unmatched provider quantity or unidentified usage destination"
                if matched_units > denominator:
                    denominator = Decimal(0)
                    reason = "Observed usage exceeds provider quantity"
            if not specifications and driver == "tokens":
                denominator = Decimal(0)
                reason = (
                    "No matching billable-token meter; choose a documented proxy to experiment"
                )
            elif source["category"] != "Usage" and driver == "tokens":
                denominator = Decimal(0)
                reason = "Non-usage charge requires an explicit allocation rule"
        for source in rows:
            amount = source["amount"]
            base = {
                name: source[name]
                for name in (
                    "source_cost_id",
                    "currency",
                    "sku_id",
                    "service",
                    "project",
                    "source_filename",
                    "source_sha256",
                    "ingestion_batch_id",
                )
            }
            base.update(
                time=source["start"].isoformat(),
                method=method,
                level=level,
                source_amount=amount,
                version=VERSION,
            )
            if amount is None:
                ledger.append(
                    {
                        **base,
                        "destination": None,
                        "amount": None,
                        "reason": "Source amount unavailable",
                        "evidence": [],
                    }
                )
                continue
            if method == "Provider labels":
                label = LEVELS[level]
                target = canonical(source["labels"].get(label), label)
                ledger.append(
                    {
                        **base,
                        "destination": target,
                        "amount": amount,
                        "reason": f"Provider label {label}"
                        if target
                        else f"Missing provider label {label}",
                        "evidence": [{"label": label, "value": source["labels"].get(label)}],
                    }
                )
                continue
            assigned = Decimal(0)
            eligible = sorted(
                (target, weight) for target, weight in weights.items() if target and weight > 0
            )
            with localcontext() as context:
                context.prec = 128
                quantum = Decimal(1).scaleb(-max(12, -int(amount.as_tuple().exponent)))
                for index, (target, weight) in enumerate(eligible):
                    if denominator <= 0:
                        break
                    portion = (amount * weight / denominator).quantize(
                        quantum, rounding=ROUND_DOWN
                    )
                    if (
                        index == len(eligible) - 1
                        and sum((w for _, w in eligible), Decimal(0)) == denominator
                    ):
                        portion = amount - assigned
                    assigned += portion
                    ledger.append(
                        {
                            **base,
                            "destination": target,
                            "amount": portion,
                            "reason": reason,
                            "weight": weight,
                            "denominator": denominator,
                            "evidence": contributors[target],
                        }
                    )
                remainder = amount - assigned
            if remainder or not eligible or denominator <= 0:
                ledger.append(
                    {
                        **base,
                        "destination": None,
                        "amount": remainder,
                        "reason": reason,
                        "matched_units": matched_units,
                        "denominator": denominator,
                        "evidence": contributors.get(None, []),
                    }
                )
    totals = defaultdict(Decimal)
    for row in ledger:
        if row["amount"] is not None:
            totals[row["destination"]] += row["amount"]
    source_total = sum(
        (source["amount"] for source in sources if source["amount"] is not None), Decimal(0)
    )
    allocated = sum((value for target, value in totals.items() if target is not None), Decimal(0))
    unallocated = totals[None]
    if allocated + unallocated != source_total:
        raise AssertionError("Allocation did not reconcile to source charges")
    return {
        "version": VERSION,
        "method": method,
        "level": level,
        "currency": currency,
        "cost_basis": field,
        "driver": driver if method == "Usage proportions" else None,
        "normalize": (normalize or driver == "requests")
        if method == "Usage proportions"
        else False,
        "source_total": source_total,
        "allocated": allocated,
        "unallocated": unallocated,
        "source_records": len(sources),
        "missing_amounts": sum(source["amount"] is None for source in sources),
        "usage_records": len(evidence),
        "destinations": dict(totals),
        "ledger": ledger,
        "input_hash": hashlib.sha256(
            json.dumps([sources, evidence], sort_keys=True, default=str).encode()
        ).hexdigest(),
    }


def reconcile_requests(
    costs: list[dict],
    usage: list[dict],
    local: list[dict],
    result: dict,
    bindings: dict | None = None,
) -> list[dict]:
    """Assess request evidence without inferring a charge from activity or time alone.

    A known input/output meter needs positive provider quantity, a source amount,
    project/time agreement and actual label/ledger linkage. Observed export times
    are boundaries, never promises of complete billing data before that time.
    """
    bindings = token_bindings() if bindings is None else bindings
    evidence = usage_evidence([*usage, *local])
    imported = {row["usage_id"] for row in usage}
    sources = [
        _source(row, index, result["cost_basis"])
        for index, row in enumerate(costs, 1)
        if (row.get("billing_currency") or row.get("BillingCurrency")) == result["currency"]
    ]
    by_sku = defaultdict(list)
    for source in sources:
        by_sku[source["sku_id"]].append(source)
    ledger_links = defaultdict(set)
    for row in result["ledger"]:
        if row["destination"] is not None and row["amount"] is not None:
            for item in row["evidence"]:
                if item.get("usage_id") and (number(item.get("weight")) or Decimal(0)) > 0:
                    ledger_links[item["usage_id"]].add(row["source_cost_id"])
    records = []
    for request in evidence:
        target = request[LEVELS[result["level"]]]
        binding = bindings.get(request["model"])
        required = set()
        state, reason = "PENDING", "No matching provider charge evidence"
        invalid_usage = (
            request["input"] is None
            or request["output"] is None
            or any(
                value < 0
                for value in (
                    request["input"],
                    request["output"],
                    request["cached"],
                    request["thinking"],
                )
                if value is not None
            )
        )
        if binding:
            if request["input"] is not None and request["input"] - request["cached"] > 0:
                required.add(binding["input_sku"])
            if request["output"] is not None and request["output"] + request["thinking"] > 0:
                required.add(binding["output_sku"])
        candidate_sources = [
            source
            for sku in required
            for source in by_sku[sku]
            if source["project"] == request["project"]
        ]
        latest = max((source["end"] for source in candidate_sources), default=None)
        matched, source_ids = set(), set()
        for source in candidate_sources:
            if (
                not (source["start"] <= request["time"] < source["end"])
                or source["amount"] is None
            ):
                continue
            if (
                source["category"] != "Usage"
                or source["quantity"] is None
                or source["quantity"] <= 0
            ):
                continue
            if source["region"] and source["region"] != request["location"]:
                continue
            if result["method"] == "Provider labels":
                labels = source["labels"]
                label = LEVELS[result["level"]]
                target_matches = target and canonical(labels.get(label), label) == target
                run_matches = (
                    request["run_id"]
                    and canonical(labels.get("run_id"), "run_id") == request["run_id"]
                )
                task_matches = (
                    request["task_id"]
                    and canonical(labels.get("task_id"), "task_id") == request["task_id"]
                )
                linked = target_matches and (run_matches or task_matches)
            else:
                linked = source["source_cost_id"] in ledger_links[request["usage_id"]]
            if linked:
                matched.add(source["sku_id"])
                source_ids.add(source["source_cost_id"])
        if target is None:
            state, reason = "MISSING_IDENTITY", "Department or destination identity is missing"
        elif not request["project"]:
            state, reason = "MISSING_IDENTITY", "Request project identity is missing"
        elif invalid_usage:
            state, reason = (
                "INCOMPLETE_USAGE",
                "Token measurements are missing; zero cost cannot be established",
            )
        elif (
            not binding
            or request["provider"] != "gcp"
            or request["operation"] != binding["operation"]
            or request["location"] != binding["location"]
            or request["unsupported"]
            or request["cached"] > 0
            or not required
        ):
            state, reason = (
                "UNSUPPORTED",
                "Request meter coverage cannot be verified with the configured mappings",
            )
        elif request["usage_id"] not in imported and result["method"] == "Usage proportions":
            state, reason = (
                "NOT_IMPORTED",
                "Local request has not reached the selected telemetry import",
            )
        elif matched == required:
            state, reason = (
                "EVIDENCED",
                "Required input/output charge evidence is linked; this is not final invoice reconciliation",
            )
        elif matched:
            state, reason = (
                "PARTIAL",
                "Some required input/output provider charge evidence is still missing",
            )
        elif latest is not None and request["time"] >= latest:
            state, reason = (
                "PROVIDER_BEHIND",
                "Latest observed model charge window ends before this request",
            )
        elif result["method"] == "Provider labels":
            state, reason = (
                "UNMATCHED",
                "No charge matches the department plus run/task labels and request interval",
            )
        else:
            state, reason = "UNMATCHED", "No assigned charge ledger evidence matches this request"
        records.append(
            {
                "usage_id": request["usage_id"],
                "run_id": request["run_id"],
                "destination": target,
                "time": request["time"],
                "imported": request["usage_id"] in imported,
                "state": state,
                "reason": reason,
                "required_skus": sorted(required),
                "matched_skus": sorted(matched),
                "source_cost_ids": sorted(source_ids),
                "latest_model_charge_end": latest,
            }
        )
    return records
