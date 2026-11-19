"""Pure, on-demand estimates from usage and dated public list-price evidence."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, localcontext

from sunstone.pricing import timestamp, token_bindings

UNIT_ALIASES = {
    "bytes": "By",
    "byte": "By",
    "seconds": "s",
    "second": "s",
    "byte-seconds": "By.s",
    "requests": "count",
    "request": "count",
    "tokens": "count",
    "token": "count",
}


def quote(rates: list[dict], sku: str, at, quantity, unit: str, currency: str, until=None) -> dict:
    """Only a unique flat rate with a compatible base unit is safe per record.

    Monthly/account tiers require full aggregation context, so remain unpriced.
    A usage interval crossing a price boundary is not silently priced at its start.
    """
    result = {
        "sku_id": sku,
        "quantity": quantity,
        "unit": unit,
        "currency": currency,
        "estimate": None,
    }
    try:
        date = timestamp(at)
        end = timestamp(until) if until else date
        count = Decimal(str(quantity))
        if not count.is_finite() or count < 0:
            raise ValueError("negative or invalid quantity")
    except (ValueError, TypeError, InvalidOperation):
        return {**result, "status": "Usage unavailable or invalid"}
    matches = [
        r
        for r in rates
        if r["sku_id"] == sku
        and r["currency"] == currency
        and timestamp(r["valid_from"]) <= date < timestamp(r["valid_to"])
    ]
    if len(matches) != 1:
        return {**result, "status": "Price unavailable" if not matches else "Ambiguous price"}
    rate = matches[0]
    if end < date or end > timestamp(rate["valid_to"]):
        return {**result, "status": "Usage interval crosses price coverage"}
    tiers = rate["tiers"]
    if len(tiers) != 1 or Decimal(tiers[0]["start"]) != 0:
        return {**result, "status": "Tiered price needs aggregate usage"}
    canonical = UNIT_ALIASES.get(unit.lower(), unit)
    if canonical != rate["base_unit"]:
        return {**result, "status": "Unit does not match price"}
    factor = Decimal(rate["factor"])
    price = Decimal(tiers[0]["price"])
    with localcontext() as context:
        context.prec = 128
        cost = (count * price / factor).quantize(Decimal("0.000000000001"))
    return {
        **result,
        "estimate": cost,
        "status": "Estimated",
        "price_version_id": rate["price_version_id"],
        "unit_price": price,
        "pricing_unit": rate["usage_unit"],
        "base_conversion_factor": factor,
        "valid_from": rate["valid_from"],
        "valid_to": rate["valid_to"],
        "description": rate["description"],
    }


def provider_estimates(rows: list[dict], catalog: dict, currency: str) -> list[dict]:
    result = []
    for index, row in enumerate(rows):
        if row.get("billing_currency") != currency:
            continue
        rated = quote(
            catalog.get("rates", []),
            row.get("sku_id", ""),
            row.get("charge_period_start"),
            row.get("consumed_quantity"),
            row.get("consumed_unit") or "",
            currency,
            row.get("charge_period_end") or row.get("ChargePeriodEnd"),
        )
        result.append(
            {
                **rated,
                "record": row.get("cost_id") or str(index + 1),
                "time": row.get("charge_period_start"),
                "service": row.get("service_name") or "Unknown service",
            }
        )
    return result


def token_estimates(
    rows: list[dict], catalog: dict, currency: str = "USD", bindings: dict | None = None
) -> list[dict]:
    bindings = token_bindings() if bindings is None else bindings
    result = []
    for row in rows:
        binding = bindings.get(row.get("model_id"))
        metadata = row.get("metadata") or row.get("metadata_json") or {}
        metadata = json.loads(metadata) if isinstance(metadata, str) else metadata
        provider_usage = metadata.get("provider_usage") or {}
        status = "Model has no SKU mapping"
        components = []
        if (
            binding
            and row.get("provider") == "gcp"
            and row.get("operation_name") == binding["operation"]
        ):
            status = "Estimated"
            modalities = [
                item.get("modality")
                for field in ("prompt_tokens_details", "candidates_tokens_details")
                for item in provider_usage.get(field) or []
            ]
            if (
                metadata.get("cached_content_token_count")
                or provider_usage.get("cached_content_token_count")
                or metadata.get("cached_tokens")
                or metadata.get("batch")
                or provider_usage.get("tool_use_prompt_token_count")
                or provider_usage.get("traffic_type")
                not in (None, "ON_DEMAND", "TRAFFIC_TYPE_UNSPECIFIED")
                or any(modality not in ("TEXT", None) for modality in modalities)
                or metadata.get("vertex_location", binding["location"]) != binding["location"]
            ):
                status = "Request variant has no price mapping"
            else:
                for direction in ("input", "output"):
                    quantity = row.get(direction + "_tokens")
                    if direction == "output" and quantity not in (None, ""):
                        try:
                            quantity = Decimal(str(quantity)) + Decimal(
                                str(provider_usage.get("thoughts_token_count") or 0)
                            )
                        except InvalidOperation:
                            quantity = None
                    component = quote(
                        catalog.get("rates", []),
                        binding[direction + "_sku"],
                        row.get("occurred_at"),
                        quantity,
                        "tokens",
                        currency,
                    )
                    components.append({**component, "direction": direction})
                if any(c["estimate"] is None for c in components):
                    status = "; ".join(
                        dict.fromkeys(c["status"] for c in components if c["estimate"] is None)
                    )
        with localcontext() as context:
            context.prec = 128
            total = (
                sum((c["estimate"] for c in components), Decimal(0))
                if status == "Estimated"
                else None
            )
        result.append(
            {
                "usage_id": row.get("usage_id"),
                "time": row.get("occurred_at"),
                "model": row.get("model_id"),
                "task_id": row.get("task_id") or metadata.get("document_id"),
                "run_id": metadata.get("run_id"),
                "currency": currency,
                "estimate": total,
                "status": status,
                "components": components,
                "basis": binding.get("basis") if binding else None,
            }
        )
    return result
