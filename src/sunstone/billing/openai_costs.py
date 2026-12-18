"""Download one billing month of OpenAI cost and token usage, and convert the cost to FOCUS.

Reads OpenAI's organization APIs with an Admin key:

- GET /v1/organization/costs: cost by day, project, line item and API key. `amount` is the
  cost; `list_amount` is the cost at list prices, before discounts, but is often missing:
  then ListCost is assumed equal to the cost, and the row's x_ListCostSource says so. Amounts are dollars, as
  JSON numbers (read as Decimal, never as float). Only daily buckets exist.
- GET /v1/organization/usage/completions: token and request counts by day and model. Other
  usage endpoints (images, audio, embeddings and so on) are not read yet.

OpenAI's API gives no way to look up the organization's ID, which FOCUS needs as the
BillingAccountId, so it comes from organization_id in the [openai] section of config.toml.
The docs read so far do not say how fresh the data is or when a month is final; a month
downloaded again replaces its earlier load.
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

PROVIDER = "openai"
BASE_URL = "https://api.openai.com"
COST_PATH = "/v1/organization/costs"
USAGE_PATH = "/v1/organization/usage/completions"
DAYS_PER_PAGE = "31"  # a whole month of daily buckets in one page, the most usage allows
COST_GROUP_BY = ("project_id", "line_item", "api_key_id")
USAGE_GROUP_BY = ("model",)
SERVICE_NAME = "OpenAI API"
COST_SOURCE_SYSTEM = "openai-costs-api"
USAGE_SOURCE_SYSTEM = "openai-usage-api"
NO_MODEL = "(no model)"
NAMES = vendor_api.SourceNames(
    provider=PROVIDER,
    display_name="OpenAI",
    raw_file_prefix="openai-api",
    focus_file_prefix="openai-focus",
    cost_source_system=COST_SOURCE_SYSTEM,
    usage_source_system=USAGE_SOURCE_SYSTEM,
    transformation_version="openai-cost-to-focus-1.2-v1",
)
# The fields of a completions usage result that name its group rather than count anything.
USAGE_GROUP_FIELDS = {
    "object",
    "model",
    "project_id",
    "user_id",
    "api_key_id",
    "batch",
    "service_tier",
    "api_source",
    "completion_window",
}
COUNT_METRICS = {"num_model_requests"}
# Where each row's ListCost came from, in its x_ListCostSource column. OpenAI often sends no
# list_amount; FOCUS 1.2 requires a ListCost, so, as agreed, Sunstone then assumes no discount
# and says so on the row.
LIST_COST_REPORTED = "OpenAI list_amount"
LIST_COST_ASSUMED = "assumed equal to amount: OpenAI reported no list_amount"


def api_client(admin_key: str) -> vendor_api.GetJson:
    """A GetJson for OpenAI's API, authenticated with an Admin key."""
    return vendor_api.http_get_json(
        BASE_URL, {"Authorization": f"Bearer {admin_key}", "User-Agent": "Sunstone"}
    )


def download_month(
    get_json: vendor_api.GetJson,
    provenance_run: ProvenanceRun,
    raw_data_dir: Path,
    billing_period: str,
    now: datetime,
    *,
    organization_id: str,
    force: bool = False,
) -> vendor_api.VendorDownload | vendor_api.UnchangedMonth | None:
    """Read one billing month's cost and usage, save the answers, and convert the cost.

    Returns None, saving nothing, when no whole day of the month has passed yet, and an
    UnchangedMonth, saving nothing, when the figures match the last download (unless force).
    """
    if not organization_id.strip():
        raise ValueError("organization_id must be OpenAI's organization ID, such as org-...")
    window = vendor_api.month_window(billing_period, now)
    if window is None:
        return None
    start, end = window
    range_params = [
        ("start_time", str(int(start.timestamp()))),
        ("end_time", str(int(end.timestamp()))),
        ("bucket_width", "1d"),
        ("limit", DAYS_PER_PAGE),
    ]
    pages = {"billing_period": billing_period, "provenance_run": provenance_run}
    cost_pages = vendor_api.read_all_pages(
        get_json,
        COST_PATH,
        range_params + [("group_by", name) for name in COST_GROUP_BY],
        page_parameter="page",
        provider=PROVIDER,
        source=f"OpenAI GET {COST_PATH}",
        **pages,
    )
    usage_pages = vendor_api.read_all_pages(
        get_json,
        USAGE_PATH,
        range_params + [("group_by", name) for name in USAGE_GROUP_BY],
        page_parameter="page",
        provider=PROVIDER,
        source=f"OpenAI GET {USAGE_PATH}",
        **pages,
    )
    document = {
        "Provider": PROVIDER,
        "BillingPeriod": billing_period,
        "Start": vendor_api.focus_time(start),
        "End": vendor_api.focus_time(end),
        "Organization": {"id": organization_id},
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
    """One FOCUS 1.2 row per cost result: per day, project, line item and API key."""
    month_start = datetime.strptime(document["BillingPeriod"], "%Y-%m").replace(tzinfo=UTC)
    rows = []
    for page in document["Responses"]["cost"]:
        for bucket in page["data"]:
            day_start = datetime.fromtimestamp(bucket["start_time"], UTC)
            day_end = datetime.fromtimestamp(bucket["end_time"], UTC)
            for result in bucket["results"]:
                where = f"An OpenAI cost result for {vendor_api.focus_time(day_start)}"
                amount = result["amount"]
                currency = vendor_api.usd_only(amount["currency"], where)
                cost = vendor_api.decimal_text(Decimal(str(amount["value"])))
                list_amount = result.get("list_amount")
                if list_amount is None:
                    list_cost, list_cost_source = cost, LIST_COST_ASSUMED
                else:
                    vendor_api.usd_only(list_amount["currency"], where)
                    list_cost = vendor_api.decimal_text(Decimal(str(list_amount["value"])))
                    list_cost_source = LIST_COST_REPORTED
                quantity = result.get("quantity")
                rows.append(
                    {
                        "BilledCost": cost,
                        "BillingAccountId": document["Organization"]["id"],
                        "BillingAccountName": "",
                        "BillingCurrency": currency,
                        "BillingPeriodStart": vendor_api.focus_time(month_start),
                        "BillingPeriodEnd": vendor_api.focus_time(
                            vendor_api.month_end(month_start)
                        ),
                        "ChargeCategory": "Usage",
                        "ChargeClass": "",
                        "ChargeDescription": result.get("line_item") or "(no line item)",
                        "ChargePeriodStart": vendor_api.focus_time(day_start),
                        "ChargePeriodEnd": vendor_api.focus_time(day_end),
                        "ContractedCost": cost,
                        "EffectiveCost": cost,
                        "InvoiceIssuerName": "OpenAI",
                        "ListCost": list_cost,
                        "PricingQuantity": ""
                        if quantity is None
                        else vendor_api.decimal_text(Decimal(str(quantity))),
                        "PricingUnit": result.get("quantity_unit") or "",
                        "ProviderName": "OpenAI",
                        "PublisherName": "OpenAI",
                        "ServiceCategory": vendor_api.AI_SERVICE_CATEGORY,
                        "ServiceName": SERVICE_NAME,
                        "SubAccountId": result.get("project_id") or "",
                        "ResourceId": result.get("api_key_id") or "",
                        "x_LineItem": result.get("line_item") or "",
                        "x_Model": result.get("model") or "",
                        "x_ModelFamily": result.get("model_family") or "",
                        "x_TokenType": result.get("token_type") or "",
                        "x_ListCostSource": list_cost_source,
                    }
                )
    return rows


def usage_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    """One sunstone.provider_usage_metric row per day, model and count."""
    rows = []
    for page in document["Responses"]["usage"]:
        for bucket in page["data"]:
            period_start = datetime.fromtimestamp(bucket["start_time"], UTC)
            period_end = datetime.fromtimestamp(bucket["end_time"], UTC)
            for result in bucket["results"]:
                for metric_name, value in result.items():
                    if metric_name in USAGE_GROUP_FIELDS or value is None:
                        continue
                    rows.append(
                        {
                            "provider": PROVIDER,
                            "source_system": USAGE_SOURCE_SYSTEM,
                            "service_name": SERVICE_NAME,
                            "region_id": vendor_api.NO_REGION,
                            "model_id": result.get("model") or NO_MODEL,
                            "metric_name": metric_name,
                            "metric_unit": "Count" if metric_name in COUNT_METRICS else "Tokens",
                            "period_start": period_start,
                            "period_end": period_end,
                            "metric_value": value,
                            "billing_period": document["BillingPeriod"],
                        }
                    )
    return rows
