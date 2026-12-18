"""Anthropic's and OpenAI's cost and usage downloads, from hand-written API responses.

Every ID and amount here is made up. The expected figures are worked out by hand from the
responses: Anthropic reports amounts in cents as decimal text, OpenAI in dollars as numbers.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sunstone import provider_usage
from sunstone.billing import anthropic_costs, openai_costs, vendor_api
from sunstone.focus_dataset import read_focus_csv, validate_focus_data
from sunstone.provenance import ProvenanceRun, read_provenance_events

ADMIN_KEY = "sk-admin-NOT-A-REAL-KEY"
NOW = datetime(2026, 12, 17, 15, 30, tzinfo=UTC)

# --- Anthropic ------------------------------------------------------------------------------

ANTHROPIC_ORGANIZATION = {"id": "00000000-0000-0000-0000-00000000000a", "name": "Example org"}


def anthropic_cost_row(
    day: str, model: str | None, token_type: str | None, cents: str, list_cents: str
) -> dict:
    return {
        "starting_at": f"2026-11-{day}T00:00:00Z",
        "ending_at": f"2026-11-{int(day) + 1:02d}T00:00:00Z",
        "group": {
            "workspace_id": "wrkspc_EXAMPLE",
            "api_key_id": "apikey_EXAMPLE",
            "model": model,
            "speed": "standard" if model else None,
            "product": "messages_api",
            "cost_type": "tokens" if token_type else "web_search",
            "token_type": token_type,
        },
        "cost": {"currency": "USD", "amount": cents, "list_amount": list_cents, "requests": None},
    }


ANTHROPIC_COST_PAGES = [
    {
        "data": [
            anthropic_cost_row(
                "03", "claude-sonnet-5", "output_tokens", "41280.000000", "51600.000000"
            ),
        ],
        "has_more": True,
        "next_page": "page_2",
        "data_refreshed_at": "2026-12-17T12:00:00Z",
    },
    {
        "data": [anthropic_cost_row("04", None, None, "1.500000", "1.500000")],
        "has_more": False,
        "next_page": None,
        "data_refreshed_at": "2026-12-17T12:00:00Z",
    },
]
ANTHROPIC_USAGE_PAGES = [
    {
        "data": [
            {
                "starting_at": "2026-11-03T00:00:00Z",
                "ending_at": "2026-11-04T00:00:00Z",
                "group": {"model": "claude-sonnet-5"},
                "usage": {
                    "uncached_input_tokens": 1000,
                    "cache_creation": {
                        "ephemeral_1h_input_tokens": 0,
                        "ephemeral_5m_input_tokens": 200,
                    },
                    "cache_read_input_tokens": 3000,
                    "output_tokens": 900,
                    "total_tokens": 5100,
                    "server_tool_use": {"web_search_requests": 2},
                    "requests": 40,
                },
            }
        ],
        "has_more": False,
        "next_page": None,
        "data_refreshed_at": "2026-12-17T12:00:00Z",
    }
]


class FakeApi:
    """Answers GET requests from a table of pages, keyed by path, and records each request."""

    def __init__(self, pages_by_path: dict[str, list[dict]]) -> None:
        self.pages_by_path = {path: list(pages) for path, pages in pages_by_path.items()}
        self.requests: list[tuple[str, list[tuple[str, str]]]] = []

    def __call__(self, path: str, params: list[tuple[str, str]]) -> dict:
        self.requests.append((path, params))
        return self.pages_by_path[path].pop(0)


def anthropic_document() -> dict:
    return {
        "Provider": "anthropic",
        "BillingPeriod": "2026-11",
        "Start": "2026-11-01T00:00:00Z",
        "End": "2026-12-01T00:00:00Z",
        "Organization": ANTHROPIC_ORGANIZATION,
        "Responses": {"cost": ANTHROPIC_COST_PAGES, "usage": ANTHROPIC_USAGE_PAGES},
    }


def test_anthropic_cents_become_dollars_in_valid_focus_rows() -> None:
    rows = anthropic_costs.focus_rows(anthropic_document())

    first = rows[0]
    # 41,280 cents is $412.80 after discounts; 51,600 cents is $516.00 at list prices.
    assert Decimal(first["BilledCost"]) == Decimal("412.80")
    assert Decimal(first["EffectiveCost"]) == Decimal("412.80")
    assert Decimal(first["ContractedCost"]) == Decimal("412.80")
    assert Decimal(first["ListCost"]) == Decimal("516.00")
    assert first["BillingCurrency"] == "USD"
    assert first["ChargePeriodStart"] == "2026-11-03T00:00:00Z"
    assert first["ChargePeriodEnd"] == "2026-11-04T00:00:00Z"
    assert first["BillingPeriodStart"] == "2026-11-01T00:00:00Z"
    assert first["BillingPeriodEnd"] == "2026-12-01T00:00:00Z"
    assert first["ProviderName"] == first["PublisherName"] == first["InvoiceIssuerName"]
    assert first["ProviderName"] == "Anthropic"
    assert first["ServiceCategory"] == "AI and Machine Learning"
    assert first["BillingAccountId"] == ANTHROPIC_ORGANIZATION["id"]
    assert first["SubAccountId"] == "wrkspc_EXAMPLE"
    assert first["ResourceId"] == "apikey_EXAMPLE"
    assert first["x_Model"] == "claude-sonnet-5"
    assert first["x_TokenType"] == "output_tokens"
    # The second page is read too: a web search charge with no model, 1.5 cents.
    assert Decimal(rows[1]["BilledCost"]) == Decimal("0.015")
    assert rows[1]["x_Model"] == ""
    assert rows[1]["x_CostType"] == "web_search"

    report = validate_focus_data(vendor_api.focus_csv(rows), "1.2")
    assert report.ok, report.errors


def test_anthropic_cost_in_another_currency_is_refused() -> None:
    document = anthropic_document()
    document["Responses"]["cost"] = [
        {
            **ANTHROPIC_COST_PAGES[1],
            "data": [
                {
                    **ANTHROPIC_COST_PAGES[1]["data"][0],
                    "cost": {"currency": "EUR", "amount": "1.0", "list_amount": "1.0"},
                }
            ],
        }
    ]
    with pytest.raises(ValueError, match="EUR"):
        anthropic_costs.focus_rows(document)


def test_anthropic_usage_is_one_row_per_model_metric_and_day() -> None:
    rows = anthropic_costs.usage_rows(anthropic_document())

    values = {row["metric_name"]: row["metric_value"] for row in rows}
    assert values == {
        "uncached_input_tokens": 1000,
        "cache_creation.ephemeral_1h_input_tokens": 0,
        "cache_creation.ephemeral_5m_input_tokens": 200,
        "cache_read_input_tokens": 3000,
        "output_tokens": 900,
        "server_tool_use.web_search_requests": 2,
        "requests": 40,
    }
    units = {row["metric_name"]: row["metric_unit"] for row in rows}
    assert units["output_tokens"] == "Tokens"
    assert units["requests"] == units["server_tool_use.web_search_requests"] == "Count"
    row = rows[0]
    assert row["provider"] == "anthropic"
    assert row["model_id"] == "claude-sonnet-5"
    assert row["period_start"] == datetime(2026, 11, 3, tzinfo=UTC)
    assert row["period_end"] == datetime(2026, 11, 4, tzinfo=UTC)
    assert row["billing_period"] == "2026-11"


def test_anthropic_download_reads_every_page_and_records_each_step(tmp_path: Path) -> None:
    api = FakeApi(
        {
            anthropic_costs.ORGANIZATION_PATH: [ANTHROPIC_ORGANIZATION],
            anthropic_costs.COST_PATH: ANTHROPIC_COST_PAGES,
            anthropic_costs.USAGE_PATH: ANTHROPIC_USAGE_PAGES,
        }
    )
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    download = anthropic_costs.download_month(api, run, tmp_path / "raw", "2026-11", NOW)

    assert download is not None
    cost_requests = [params for path, params in api.requests if path == anthropic_costs.COST_PATH]
    assert len(cost_requests) == 2
    assert ("starting_at", "2026-11-01T00:00:00Z") in cost_requests[0]
    assert ("ending_at", "2026-12-01T00:00:00Z") in cost_requests[0]
    assert ("page", "page_2") in cost_requests[1]
    assert download.charge_count == 2
    assert download.usage_row_count == 7
    _, csv_rows = read_focus_csv(download.focus_csv_path.read_bytes())
    assert len(csv_rows) == 2
    metadata = json.loads(download.focus_metadata_path.read_text(encoding="utf-8"))
    assert metadata["SourceSystem"] == anthropic_costs.COST_SOURCE_SYSTEM
    assert metadata["SnapshotKey"] == "billing-month:2026-11"
    assert metadata["FocusVersion"] == "1.2"
    assert metadata["RecordCount"] == 2

    events = read_provenance_events(tmp_path / "events.jsonl")
    kinds = [event.event_type for event in events]
    assert kinds.count("api_request") == 4  # the organization, two cost pages, one usage page
    assert kinds.count("file_download") == 1
    assert kinds.count("transformation") == 1
    download_event = next(e for e in events if e.event_type == "file_download")
    transformation = next(e for e in events if e.event_type == "transformation")
    assert transformation.inputs == (download_event.event_id,)
    assert all(event.provider == "anthropic" for event in events)


def test_the_months_to_download_stop_before_today() -> None:
    assert vendor_api.month_window("2026-11", NOW) == (
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    # The current month runs to the start of today: today's figures are still arriving.
    assert vendor_api.month_window("2026-12", NOW) == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2026, 12, 17, tzinfo=UTC),
    )
    assert vendor_api.month_window("2027-01", NOW) is None
    assert vendor_api.month_window("2026-12", datetime(2026, 12, 1, 9, tzinfo=UTC)) is None


# --- OpenAI ---------------------------------------------------------------------------------

OPENAI_ORGANIZATION_ID = "org-EXAMPLE"
# 1 December 2026 00:00 UTC and 2 December 2026 00:00 UTC, in Unix seconds.
DEC_1 = 1_796_083_200
DEC_2 = DEC_1 + 86_400


def openai_cost_page(value: Decimal, list_value: Decimal | None) -> dict:
    return {
        "object": "page",
        "data": [
            {
                "object": "bucket",
                "start_time": DEC_1,
                "end_time": DEC_2,
                "results": [
                    {
                        "object": "organization.costs.result",
                        "amount": {"value": value, "currency": "usd"},
                        "list_amount": None
                        if list_value is None
                        else {"value": list_value, "currency": "usd"},
                        "line_item": "gpt-5.5, output",
                        "project_id": "proj_EXAMPLE",
                        "api_key_id": "key_EXAMPLE",
                        "model": "gpt-5.5",
                        "model_family": "gpt-5.5",
                        "quantity": Decimal("12000"),
                        "quantity_unit": "tokens",
                        "token_type": "output",
                    }
                ],
            }
        ],
        "has_more": False,
        "next_page": None,
    }


OPENAI_USAGE_PAGE = {
    "object": "page",
    "data": [
        {
            "object": "bucket",
            "start_time": DEC_1,
            "end_time": DEC_2,
            "results": [
                {
                    "object": "organization.usage.completions.result",
                    "input_tokens": 5000,
                    "input_cached_tokens": 1000,
                    "output_tokens": 12000,
                    "num_model_requests": 30,
                    "model": "gpt-5.5",
                    "project_id": None,
                    "batch": None,
                }
            ],
        }
    ],
    "has_more": False,
    "next_page": None,
}


def openai_document(list_value: Decimal | None = Decimal("0.18")) -> dict:
    return {
        "Provider": "openai",
        "BillingPeriod": "2026-12",
        "Start": "2026-12-01T00:00:00Z",
        "End": "2026-12-17T00:00:00Z",
        "Organization": {"id": OPENAI_ORGANIZATION_ID},
        "Responses": {
            "cost": [openai_cost_page(Decimal("0.12"), list_value)],
            "usage": [OPENAI_USAGE_PAGE],
        },
    }


def test_openai_costs_become_valid_focus_rows() -> None:
    rows = openai_costs.focus_rows(openai_document())

    (row,) = rows
    assert Decimal(row["BilledCost"]) == Decimal("0.12")
    assert Decimal(row["EffectiveCost"]) == Decimal("0.12")
    assert Decimal(row["ContractedCost"]) == Decimal("0.12")
    assert Decimal(row["ListCost"]) == Decimal("0.18")
    assert row["BillingCurrency"] == "USD"
    assert row["ChargePeriodStart"] == "2026-12-01T00:00:00Z"
    assert row["ChargePeriodEnd"] == "2026-12-02T00:00:00Z"
    assert row["BillingPeriodStart"] == "2026-12-01T00:00:00Z"
    assert row["BillingPeriodEnd"] == "2027-01-01T00:00:00Z"
    assert row["ProviderName"] == "OpenAI"
    assert row["BillingAccountId"] == OPENAI_ORGANIZATION_ID
    assert row["SubAccountId"] == "proj_EXAMPLE"
    assert row["ResourceId"] == "key_EXAMPLE"
    assert row["ChargeDescription"] == "gpt-5.5, output"
    assert Decimal(row["PricingQuantity"]) == 12000
    assert row["PricingUnit"] == "tokens"

    report = validate_focus_data(vendor_api.focus_csv(rows), "1.2")
    assert report.ok, report.errors


def test_an_openai_cost_without_a_list_price_assumes_no_discount_and_says_so() -> None:
    (row,) = openai_costs.focus_rows(openai_document(list_value=None))

    assert Decimal(row["ListCost"]) == Decimal(row["BilledCost"]) == Decimal("0.12")
    assert row["x_ListCostSource"] == openai_costs.LIST_COST_ASSUMED


def test_an_openai_list_price_when_given_is_used() -> None:
    (row,) = openai_costs.focus_rows(openai_document())

    assert row["x_ListCostSource"] == openai_costs.LIST_COST_REPORTED


def test_openai_usage_is_one_row_per_model_metric_and_day() -> None:
    rows = openai_costs.usage_rows(openai_document())

    values = {row["metric_name"]: row["metric_value"] for row in rows}
    assert values == {
        "input_tokens": 5000,
        "input_cached_tokens": 1000,
        "output_tokens": 12000,
        "num_model_requests": 30,
    }
    assert {row["model_id"] for row in rows} == {"gpt-5.5"}
    assert rows[0]["period_start"] == datetime(2026, 12, 1, tzinfo=UTC)


def test_openai_download_reads_the_month_to_today_and_converts_it(tmp_path: Path) -> None:
    api = FakeApi(
        {
            openai_costs.COST_PATH: [openai_cost_page(Decimal("0.12"), Decimal("0.18"))],
            openai_costs.USAGE_PATH: [OPENAI_USAGE_PAGE],
        }
    )
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    download = openai_costs.download_month(
        api, run, tmp_path / "raw", "2026-12", NOW, organization_id=OPENAI_ORGANIZATION_ID
    )

    assert download is not None
    (cost_request,) = [params for path, params in api.requests if path == openai_costs.COST_PATH]
    assert ("start_time", str(DEC_1)) in cost_request
    assert ("end_time", str(DEC_1 + 16 * 86_400)) in cost_request
    assert download.charge_count == 1
    assert download.usage_row_count == 4


def test_a_refused_request_names_the_path_and_status_but_not_the_key() -> None:
    def refuse(request: urllib.request.Request, timeout: float) -> None:
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", None, io.BytesIO(b'{"error": "invalid key"}')
        )

    get_json = vendor_api.http_get_json(
        "https://api.example.test", {"x-api-key": ADMIN_KEY}, opener=refuse
    )
    with pytest.raises(vendor_api.ApiRequestError) as refused:
        get_json("/v1/costs", [("limit", "1")])

    assert "GET /v1/costs returned HTTP 401" in str(refused.value)
    assert "invalid key" in str(refused.value)
    assert ADMIN_KEY not in str(refused.value)


# --- Loading the token usage ----------------------------------------------------------------


def test_the_usage_loader_reads_each_providers_document() -> None:
    assert (
        len(
            provider_usage.usage_rows_of(anthropic_costs.USAGE_SOURCE_SYSTEM, anthropic_document())
        )
        == 7
    )
    assert (
        len(provider_usage.usage_rows_of(openai_costs.USAGE_SOURCE_SYSTEM, openai_document())) == 4
    )
    with pytest.raises(ValueError, match="unknown"):
        provider_usage.usage_rows_of("unknown-source", {})


def test_a_month_that_fails_to_convert_keeps_the_answers_as_evidence(tmp_path: Path) -> None:
    euro_page = {
        **ANTHROPIC_COST_PAGES[1],
        "data": [
            {
                **ANTHROPIC_COST_PAGES[1]["data"][0],
                "cost": {"currency": "EUR", "amount": "1.0", "list_amount": "1.0"},
            }
        ],
    }
    api = FakeApi(
        {
            anthropic_costs.ORGANIZATION_PATH: [ANTHROPIC_ORGANIZATION],
            anthropic_costs.COST_PATH: [euro_page],
            anthropic_costs.USAGE_PATH: ANTHROPIC_USAGE_PAGES,
        }
    )
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    with pytest.raises(ValueError, match="EUR"):
        anthropic_costs.download_month(api, run, tmp_path / "raw", "2026-11", NOW)

    (saved,) = (tmp_path / "raw").rglob("anthropic-api_*.json")
    assert json.loads(saved.read_text(encoding="utf-8"))["Responses"]["cost"] == [euro_page]
    assert not list((tmp_path / "raw").rglob("*.csv"))
    events = read_provenance_events(tmp_path / "events.jsonl")
    download_event = next(e for e in events if e.event_type == "file_download")
    assert download_event.status == "success"
    assert download_event.destination == str(saved)
    transformation = next(e for e in events if e.event_type == "transformation")
    assert transformation.status == "failure"
    assert "EUR" in transformation.error_message
    assert transformation.inputs == (download_event.event_id,)


# --- Unchanged months -----------------------------------------------------------------------


def anthropic_api() -> FakeApi:
    return FakeApi(
        {
            anthropic_costs.ORGANIZATION_PATH: [ANTHROPIC_ORGANIZATION],
            anthropic_costs.COST_PATH: [dict(page) for page in ANTHROPIC_COST_PAGES],
            anthropic_costs.USAGE_PATH: [dict(page) for page in ANTHROPIC_USAGE_PAGES],
        }
    )


def test_a_month_whose_answers_are_unchanged_is_not_saved_again(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    first = anthropic_costs.download_month(anthropic_api(), run, tmp_path / "raw", "2026-11", NOW)
    later_api = anthropic_api()
    # Anthropic refreshed its export, but no figure changed.
    for page in later_api.pages_by_path[anthropic_costs.COST_PATH]:
        page["data_refreshed_at"] = "2026-12-17T16:00:00Z"
    files_before = sorted((tmp_path / "raw").rglob("*"))

    later = anthropic_costs.download_month(
        later_api, run, tmp_path / "raw", "2026-11", NOW.replace(hour=21)
    )

    assert isinstance(later, vendor_api.UnchangedMonth)
    assert later.previous_raw_path == first.raw_path
    assert sorted((tmp_path / "raw").rglob("*")) == files_before


def test_a_changed_month_or_force_saves_a_new_download(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    anthropic_costs.download_month(anthropic_api(), run, tmp_path / "raw", "2026-11", NOW)
    changed_api = anthropic_api()
    changed_api.pages_by_path[anthropic_costs.COST_PATH][1] = {
        **ANTHROPIC_COST_PAGES[1],
        "data": [anthropic_cost_row("04", None, None, "2.500000", "2.500000")],
    }

    changed = anthropic_costs.download_month(
        changed_api, run, tmp_path / "raw", "2026-11", NOW.replace(hour=21)
    )
    forced = anthropic_costs.download_month(
        anthropic_api(), run, tmp_path / "raw", "2026-11", NOW.replace(hour=22), force=True
    )

    assert isinstance(changed, vendor_api.VendorDownload)
    assert isinstance(forced, vendor_api.VendorDownload)
    assert len(list((tmp_path / "raw").rglob("anthropic-focus_*.csv"))) == 3


def test_openai_skips_an_unchanged_month_too(tmp_path: Path) -> None:
    def api() -> FakeApi:
        return FakeApi(
            {
                openai_costs.COST_PATH: [openai_cost_page(Decimal("0.12"), Decimal("0.18"))],
                openai_costs.USAGE_PATH: [OPENAI_USAGE_PAGE],
            }
        )

    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    options = {"organization_id": OPENAI_ORGANIZATION_ID}
    openai_costs.download_month(api(), run, tmp_path / "raw", "2026-11", NOW, **options)
    later = openai_costs.download_month(
        api(), run, tmp_path / "raw", "2026-11", NOW.replace(hour=21), **options
    )

    assert isinstance(later, vendor_api.UnchangedMonth)


# --- Fast mode ------------------------------------------------------------------------------


def test_anthropic_fast_mode_charges_are_marked(tmp_path: Path) -> None:
    fast = anthropic_cost_row("05", "claude-opus-5", "output_tokens", "300.000000", "300.000000")
    fast["group"]["speed"] = "fast"
    document = anthropic_document()
    document["Responses"] = {
        "cost": [{"data": [fast], "has_more": False, "data_refreshed_at": None}],
        "usage": [],
    }

    (row,) = anthropic_costs.focus_rows(document)

    assert row["x_Speed"] == "fast"
    assert "fast mode" in row["ChargeDescription"]
    standard = anthropic_costs.focus_rows(anthropic_document())[0]
    assert standard["x_Speed"] == "standard"
    assert "fast mode" not in standard["ChargeDescription"]


def test_anthropic_cost_is_asked_for_by_speed(tmp_path: Path) -> None:
    api = anthropic_api()
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    anthropic_costs.download_month(api, run, tmp_path / "raw", "2026-11", NOW)

    cost_params = [params for path, params in api.requests if path == anthropic_costs.COST_PATH]
    groups = [value for name, value in cost_params[0] if name == "group_by[]"]
    assert "speed" in groups
    # The API takes at most 5 dimensions besides cost_type and token_type.
    assert len([g for g in groups if g not in ("cost_type", "token_type")]) <= 5
