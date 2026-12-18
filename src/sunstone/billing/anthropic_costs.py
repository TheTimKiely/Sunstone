"""Download one billing month of Anthropic cost and token usage, and convert the cost to FOCUS.

Reads Anthropic's Usage and Cost Analytics API (in beta) with an Admin API key, which only a
Claude Console organization can create:

- GET /v1/organizations/analytics/cost: cost in USD by day, workspace, API key, model,
  service tier and product, split by cost type and token type. `amount` is after discounts
  and before credits, `list_amount` at list prices; both are decimal text in cents.
- GET /v1/organizations/analytics/usage: token and request counts by day and model.
- GET /v1/organizations/me: the organization's ID, the FOCUS BillingAccountId.

Anthropic refreshes the data about every 4 hours and revises it until about 7 days after the
end of the month, so a month downloaded again replaces its earlier load. Claude Pro and Max
subscriptions are not in this API.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sunstone.billing import vendor_api
from sunstone.provenance import ProvenanceRun

logger = logging.getLogger(__name__)

PROVIDER = "anthropic"
BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"
BETA = "analytics-usage-cost-2026-08-24"
ORGANIZATION_PATH = "/v1/organizations/me"
COST_PATH = "/v1/organizations/analytics/cost"
USAGE_PATH = "/v1/organizations/analytics/usage"
PAGE_SIZE = "1000"  # the most rows a page may hold
# Five dimensions, the most a request may group by; cost_type and token_type do not count.
# At most 5 dimensions besides cost_type and token_type. speed marks fast mode, which is
# priced higher; it takes the place of service_tier, which has only ever been standard here.
COST_GROUP_BY = ("workspace_id", "api_key_id", "model", "speed", "product")
USAGE_GROUP_BY = ("model",)
SERVICE_NAME = "Claude API"
COST_SOURCE_SYSTEM = "anthropic-cost-api"
USAGE_SOURCE_SYSTEM = "anthropic-usage-api"
NO_MODEL = "(no model)"  # code execution and some flat fees are not for one model
NAMES = vendor_api.SourceNames(
    provider=PROVIDER,
    display_name="Anthropic",
    raw_file_prefix="anthropic-api",
    focus_file_prefix="anthropic-focus",
    cost_source_system=COST_SOURCE_SYSTEM,
    usage_source_system=USAGE_SOURCE_SYSTEM,
    transformation_version="anthropic-cost-to-focus-1.2-v1",
)
# Usage metrics counted in requests rather than tokens.
COUNT_METRICS = {"requests", "server_tool_use.web_search_requests"}
SKIPPED_USAGE_METRICS = {"total_tokens"}  # the sum of the token metrics, kept out of the sum


def api_client(admin_key: str) -> vendor_api.GetJson:
    """A GetJson for Anthropic's API, authenticated with an Admin API key."""
    return vendor_api.http_get_json(
        BASE_URL,
        {
            "x-api-key": admin_key,
            "anthropic-version": API_VERSION,
            "anthropic-beta": BETA,
            "user-agent": "Sunstone",
        },
    )


def download_month(
    get_json: vendor_api.GetJson,
    provenance_run: ProvenanceRun,
    raw_data_dir: Path,
    billing_period: str,
    now: datetime,
    *,
    force: bool = False,
) -> vendor_api.VendorDownload | vendor_api.UnchangedMonth | None:
    """Read one billing month's cost and usage, save the answers, and convert the cost.

    Returns None, saving nothing, when no whole day of the month has passed yet, and an
    UnchangedMonth, saving nothing, when the figures match the last download (unless force).
    """
    window = vendor_api.month_window(billing_period, now)
    if window is None:
        return None
    start, end = window
    range_params = [
        ("starting_at", vendor_api.focus_time(start)),
        ("ending_at", vendor_api.focus_time(end)),
        ("time_bucket_width", "1d"),
        ("order_by", "time"),
        ("order", "asc"),
        ("limit", PAGE_SIZE),
    ]
    pages = {"billing_period": billing_period, "provenance_run": provenance_run}
    (organization,) = vendor_api.read_all_pages(
        get_json,
        ORGANIZATION_PATH,
        [],
        page_parameter="page",
        provider=PROVIDER,
        source=f"Anthropic GET {ORGANIZATION_PATH}",
        **pages,
    )
    cost_pages = vendor_api.read_all_pages(
        get_json,
        COST_PATH,
        range_params
        + [("group_by[]", name) for name in (*COST_GROUP_BY, "cost_type", "token_type")],
        page_parameter="page",
        provider=PROVIDER,
        source=f"Anthropic GET {COST_PATH}",
        **pages,
    )
    usage_pages = vendor_api.read_all_pages(
        get_json,
        USAGE_PATH,
        range_params + [("group_by[]", name) for name in USAGE_GROUP_BY],
        page_parameter="page",
        provider=PROVIDER,
        source=f"Anthropic GET {USAGE_PATH}",
        **pages,
    )
    document = {
        "Provider": PROVIDER,
        "BillingPeriod": billing_period,
        "Start": vendor_api.focus_time(start),
        "End": vendor_api.focus_time(end),
        "Organization": {"id": organization["id"], "name": organization.get("name")},
        "Responses": {"cost": cost_pages, "usage": usage_pages},
    }
    return vendor_api.save_month(
        NAMES,
        document,
        focus_rows,
        usage_rows,
        raw_data_dir=raw_data_dir,
        now=now,
        provenance_run=provenance_run,
        force=force,
    )


def focus_rows(document: dict[str, Any]) -> list[dict[str, str]]:
    """One FOCUS 1.2 row per cost row: per day, workspace, API key, model, service tier,
    product, cost type and token type. Amounts in cents become dollars, unrounded."""
    month_start = datetime.strptime(document["BillingPeriod"], "%Y-%m").replace(tzinfo=UTC)
    organization = document["Organization"]
    rows = []
    for page in document["Responses"]["cost"]:
        for item in page["data"]:
            group, cost = item["group"], item["cost"]
            currency = vendor_api.usd_only(
                cost["currency"], f"An Anthropic cost row for {item['starting_at']}"
            )
            amount = vendor_api.decimal_text(Decimal(cost["amount"]) / vendor_api.CENTS_PER_DOLLAR)
            list_amount = vendor_api.decimal_text(
                Decimal(cost["list_amount"]) / vendor_api.CENTS_PER_DOLLAR
            )
            charge = group.get("token_type") or group.get("cost_type") or "cost"
            if group.get("speed") == "fast":
                charge = f"{charge}, fast mode"
            rows.append(
                {
                    "BilledCost": amount,
                    "BillingAccountId": organization["id"],
                    "BillingAccountName": organization.get("name") or "",
                    "BillingCurrency": currency,
                    "BillingPeriodStart": vendor_api.focus_time(month_start),
                    "BillingPeriodEnd": vendor_api.focus_time(vendor_api.month_end(month_start)),
                    "ChargeCategory": "Usage",
                    "ChargeClass": "",
                    "ChargeDescription": f"{group.get('model') or NO_MODEL}, {charge}",
                    "ChargePeriodStart": item["starting_at"],
                    "ChargePeriodEnd": item["ending_at"],
                    "ContractedCost": amount,
                    "EffectiveCost": amount,
                    "InvoiceIssuerName": "Anthropic",
                    "ListCost": list_amount,
                    "PricingQuantity": "",
                    "PricingUnit": "",
                    "ProviderName": "Anthropic",
                    "PublisherName": "Anthropic",
                    "ServiceCategory": vendor_api.AI_SERVICE_CATEGORY,
                    "ServiceName": SERVICE_NAME,
                    "SubAccountId": group.get("workspace_id") or "",
                    "ResourceId": group.get("api_key_id") or "",
                    "x_Model": group.get("model") or "",
                    "x_CostType": group.get("cost_type") or "",
                    "x_TokenType": group.get("token_type") or "",
                    "x_Speed": group.get("speed") or "",
                    "x_Product": group.get("product") or "",
                }
            )
    return rows


def usage_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    """One sunstone.provider_usage_metric row per day, model and metric. Nested counts, such
    as cache_creation.ephemeral_5m_input_tokens, are named by their path."""
    rows = []
    for page in document["Responses"]["usage"]:
        for item in page["data"]:
            period_start = _utc(item["starting_at"])
            period_end = _utc(item["ending_at"])
            for metric_name, value in _flatten(item["usage"]):
                if metric_name in SKIPPED_USAGE_METRICS:
                    continue
                rows.append(
                    {
                        "provider": PROVIDER,
                        "source_system": USAGE_SOURCE_SYSTEM,
                        "service_name": SERVICE_NAME,
                        "region_id": vendor_api.NO_REGION,
                        "model_id": item["group"].get("model") or NO_MODEL,
                        "metric_name": metric_name,
                        "metric_unit": "Count" if metric_name in COUNT_METRICS else "Tokens",
                        "period_start": period_start,
                        "period_end": period_end,
                        "metric_value": value,
                        "billing_period": document["BillingPeriod"],
                    }
                )
    return rows


def _flatten(values: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    flat = []
    for name, value in values.items():
        if isinstance(value, dict):
            flat += _flatten(value, f"{prefix}{name}.")
        elif value is not None:
            flat.append((f"{prefix}{name}", value))
    return flat


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
