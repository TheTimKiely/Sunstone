"""Native overview-first views of provider, application and monitoring evidence."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st

from sunstone import metrics
from workloads.dashboard import economics_data as data
from workloads.dashboard.data_labels import (
    APPLICATION_USAGE,
    PROVIDER_COST,
    PROVIDER_TELEMETRY,
    PROVIDER_USAGE,
    data_label,
    latest,
    snapshot_label,
)
from workloads.dashboard.presentation import (
    amount,
    chart,
    compact_number,
    frame,
    kpis,
    quantity_text,
    when,
)

POSTGRESQL_SOURCE = "PostgreSQL imports"
DOWNLOADED_AUDIT_SOURCE = "Downloaded audit"


@st.cache_data(ttl=60, max_entries=8)
def imported_data(
    project: str, period: str, providers: tuple[str, ...], aws_account_id: str | None
) -> dict:
    return data.read_postgres(project, period, providers, aws_account_id)


@st.cache_data(ttl=60, max_entries=8)
def billing_statuses(period: str, providers: tuple[str, ...]) -> list:
    return data.read_billing_status(period, providers)


@st.cache_data(ttl=60, max_entries=8)
def provider_usage_metrics(period: str) -> list[dict] | None:
    return data.read_provider_usage_metrics(period)


def default_source(page: str) -> str:
    """The Billing page starts on PostgreSQL, the only source that holds AWS charges."""
    return POSTGRESQL_SOURCE if page == "billing" else DOWNLOADED_AUDIT_SOURCE


def provider_scope(page: str) -> tuple[tuple[str, ...], str | None]:
    """Sidebar choices for the Billing and Usage pages: which providers, and one AWS account.

    AWS data exists only in PostgreSQL (there are no downloaded AWS audits), so the AWS
    checkbox is disabled while the data source is "Downloaded audit".
    """
    source = st.session_state.get(page + ":source", default_source(page))
    is_aws_available = source == POSTGRESQL_SOURCE
    with st.sidebar:
        st.markdown("**Providers**")
        chosen: list[str] = []
        for provider in data.BILLING_PROVIDERS:
            is_unavailable = provider == data.AWS and not is_aws_available
            is_ticked = st.checkbox(
                provider,
                value=True,
                key=f"{page}:provider:{provider}",
                disabled=is_unavailable,
                help="AWS charges are only in PostgreSQL. Choose PostgreSQL imports to show them."
                if is_unavailable
                else None,
            )
            if is_ticked and not is_unavailable:
                chosen.append(provider)
        providers = tuple(chosen)
        aws_account_id = st.text_input(
            "AWS account ID",
            "",
            key=page + ":aws-account",
            placeholder="All loaded AWS accounts",
            disabled=data.AWS not in providers,
            help="FOCUS SubAccountId of one AWS account. Leave blank for every loaded account.",
        ).strip()
    if not providers:
        st.info("Tick at least one provider in the sidebar.")
        st.stop()
    if aws_account_id and not re.fullmatch(r"\d{12}", aws_account_id):
        st.info("An AWS account ID is 12 digits. Leave it blank to show every loaded account.")
        st.stop()
    return providers, aws_account_id or None


@st.cache_data(ttl=30, max_entries=8)
def audit_index(roots: tuple[str, ...]) -> list[data.Audit]:
    return data.discover_audits([Path(root) for root in roots])


def settings(page: str) -> tuple[str, str, list[data.Audit]]:
    config = Path(__file__).resolve().parents[2] / "sunstone/config/gcp_config.json"
    default_project = (
        json.loads(config.read_text()).get("gcp_project", "") if config.is_file() else ""
    )
    with st.sidebar:
        st.subheader("View settings", anchor=False)
        project = st.text_input("GCP project", default_project, key=page + ":project")
        period = st.text_input(
            "Month",
            datetime.now(UTC).strftime("%Y-%m"),
            key=page + ":period",
            help="Provider records use invoice month. Application and monitoring data use UTC activity time.",
        )
        if st.button(
            "Refresh data", icon=":material/refresh:", key=page + ":refresh", width="stretch"
        ):
            audit_index.clear()
            imported_data.clear()  # every page's cached PostgreSQL reads
            billing_statuses.clear()
            provider_usage_metrics.clear()
            from workloads.dashboard.pricing_view import refresh_prices

            refresh_prices()
        st.caption(
            "Refresh reloads saved evidence. Collect new data using the instructions at the bottom of the page."
        )
    if not re.fullmatch(r"[a-zA-Z0-9-]+", project):
        st.info("Enter a valid GCP project ID.")
        st.stop()
    try:
        from sunstone.billing.gcp_audit import period_bounds

        period_bounds(period)
    except ValueError:
        st.info("Use a month such as 2026-11.")
        st.stop()
    roots = (
        tuple(os.environ["SUNSTONE_AUDIT_DIRS"].split(os.pathsep))
        if os.environ.get("SUNSTONE_AUDIT_DIRS")
        else tuple(str(path) for path in data.DEFAULT_AUDIT_ROOTS)
    )
    index = audit_index(roots)
    unreadable = [item for item in index if item.error]
    if unreadable:
        with st.sidebar.expander(f"Unreadable audits ({len(unreadable)})"):
            for item in unreadable:
                st.warning(f"{item.directory.name}: {item.error}")
    return project, period, data.select_audits(index, project, period)


def load_data(
    page: str,
    project: str,
    period: str,
    audits: list[data.Audit],
    providers: tuple[str, ...] = (data.GOOGLE_CLOUD,),
    aws_account_id: str | None = None,
) -> dict:
    """Read the page's data from the chosen source, limited to the chosen providers."""
    with st.sidebar:
        source = st.segmented_control(
            "Data source",
            [DOWNLOADED_AUDIT_SOURCE, POSTGRESQL_SOURCE],
            default=default_source(page),
            key=page + ":source",
        )
    # DATA FLOW step 9 (both): choose where the page's data comes from. "PostgreSQL imports"
    # (the Billing page's default) reads what step 8 loaded, for the ticked providers, through
    # economics_data.read_postgres. "Downloaded audit" (other pages' default) reads Google Cloud
    # audit files on disk.
    try:
        with st.spinner("Reading evidence…"):
            if source == POSTGRESQL_SOURCE:
                result = imported_data(project, period, providers, aws_account_id)
            else:
                result = data.downloaded_data(audits)
                if data.GOOGLE_CLOUD not in providers:
                    # Downloaded audits hold only Google Cloud charges.
                    result["costs"] = []
    except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
        st.error(str(exc), title="Could not read this data source")
        st.caption(
            "Check DATABASE_URL and run sunstone db init for PostgreSQL. Refresh after correcting the source."
        )
        st.stop()
    # One context line, instead of several paragraphs before the first metric.
    freshness = result.get("loaded_at")
    if not freshness and result.get("cost_audit"):
        freshness = result["cost_audit"].report.get("finished_at")
    scope = (
        " · ".join(
            f"{provider} {project if provider == data.GOOGLE_CLOUD else aws_account_id or 'all accounts'}"
            for provider in providers
        )
        if page == "billing"
        else project
    )
    st.caption(
        f"{period} · {scope} · {result['source']}"
        + (f" · Read {when(freshness)}" if freshness and page != "allocation" else "")
    )
    if result.get("unattributed_usage"):
        st.warning(
            f"{result['unattributed_usage']} older GCP application record(s) have no project ID "
            f"and are excluded. Reimport through usage sync gcp --telemetry --ingest."
        )
    result.update(project=project, period=period)
    return result


def add_data(page: str, period: str) -> None:
    with st.expander(
        "Add or refresh this data",
        expanded=False,
        icon=":material/download:",
        key=page + ":add-data",
    ):
        st.write(
            "Run this command in the repository terminal, then click Refresh data in the sidebar."
        )
        command = (
            f"sunstone billing sync gcp --billing-period {period} --ingest"
            if page == "billing"
            else f"sunstone usage sync gcp --billing-period {period} --telemetry --ingest"
        )
        st.code(command, language="powershell")
        if page == "billing":
            st.write("For AWS, download the FOCUS export and load it into PostgreSQL in one step.")
            st.code(
                f"sunstone billing download aws --billing-period {period}",
                language="powershell",
            )
        if page == "usage":
            st.write(
                "For AWS, download Amazon Bedrock's calls and tokens from CloudWatch and load "
                "them in one step."
            )
            st.code(
                f"sunstone usage download aws --billing-period {period}",
                language="powershell",
            )
        st.caption(
            "The CLI uses the project in gcp_config.json. Downloads are saved locally; --ingest "
            "also writes PostgreSQL. Viewing this dashboard does not collect new cloud data or "
            "run workloads."
        )


def source_records(
    rows: list[dict], label: str, key: str, preferred: list[str] | None = None
) -> None:
    details = st.expander(f"{label} ({len(rows):,})", expanded=False, key=key, on_change="rerun")
    if details.open:
        with details:
            st.dataframe(
                frame(rows),
                column_order=preferred,
                hide_index=True,
                alt=label + " with full source values and ingestion provenance",
            )
            st.caption(
                "Exact amounts and source details are retained. Charts use numeric values for display."
            )


def billing_status_panel(period: str, providers: tuple[str, ...]) -> None:
    """Is this month's loaded billing data current, complete and invoiced?

    The same checks as `sunstone billing check` (see sunstone/billing_status.py), except the
    S3 listing for AWS exports not yet downloaded: a page view does not call AWS.
    """
    from sunstone.billing_status import PROVIDER_LABELS, PROVISIONAL_STATUSES

    with st.container(border=True):
        st.subheader(f"Data status · {period}", anchor=False)
        try:
            statuses = billing_statuses(period, providers)
        except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
            st.error(str(exc), title="Could not check the loaded billing data")
            return
        if not statuses:
            st.info(f"No provider billing data is loaded in PostgreSQL for {period}.")
            return

        def utc_text(moment: datetime | None) -> str:
            return f"{moment:%Y-%m-%d %H:%M} UTC" if moment else "Not available"

        st.dataframe(
            [
                {
                    "Provider": PROVIDER_LABELS.get(status.provider, status.provider),
                    "Status": status.status
                    + (" (provisional)" if status.status in PROVISIONAL_STATUSES else ""),
                    "Data through": utc_text(status.data_through),
                    "Loaded": utc_text(status.loaded_at),
                    "Rows": status.row_count,
                    "Needs attention": "Yes" if status.needs_attention else "No",
                }
                for status in statuses
            ],
            hide_index=True,
            alt="Status of each provider's loaded billing data for this month",
        )
        if any(status.needs_attention for status in statuses):
            st.warning(
                "Some loaded data needs attention. Open Check details for the command that "
                "fixes each item."
            )
        with st.expander("Check details", expanded=False):
            for status in statuses:
                st.markdown(f"**{PROVIDER_LABELS.get(status.provider, status.provider)}**")
                st.markdown(
                    "\n".join(
                        f"- {finding.level}: {finding.message}" for finding in status.findings
                    )
                )
        st.caption(
            "Open and Awaiting invoice months can still change. These are the checks of "
            "`sunstone billing check`, except the S3 listing that finds AWS exports not yet "
            "downloaded; run the command for that."
        )


def provider_usage_metrics_panel(period: str) -> None:
    """Amazon Bedrock calls and tokens per model, as CloudWatch measured them.

    Measured usage, not cost, and independent of the bill: available within minutes of the
    calls, a day or two before the same usage reaches the AWS FOCUS export.
    """
    st.subheader(f"Amazon Bedrock usage from CloudWatch · {period}", anchor=False)
    try:
        rows = provider_usage_metrics(period)
    except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
        st.error(str(exc), title="Could not read the CloudWatch usage metrics")
        return
    if rows is None:
        st.info(
            "The sunstone.provider_usage_metric table does not exist yet. Run `sunstone db init`, "
            f"then `sunstone usage download aws --billing-period {period}`."
        )
        return
    if not rows:
        st.info(
            f"No Amazon Bedrock usage is loaded for {period}. Run "
            f"`sunstone usage download aws --billing-period {period}`."
        )
        return
    st.caption(
        "Calls and tokens as AWS's monitoring (CloudWatch) counted them, hour by hour: measured "
        "usage, not cost, and separate from the bill. Compare tokens with the AWS bill's "
        "ConsumedQuantity, in 1000 Tokens, once the export arrives."
    )
    totals = metrics.usage_metric_totals_by_model(rows)
    st.dataframe(
        [
            {
                key: quantity_text(value) if key not in ("Region", "Model") else value
                for key, value in row.items()
            }
            for row in totals
        ],
        hide_index=True,
        alt="Amazon Bedrock calls and tokens per region and model for this month",
    )
    model_id = st.selectbox(
        "Model", sorted({row["model_id"] for row in rows}), key="usage:bedrock-model"
    )
    daily = {
        label: {
            day["Date"]: day["Value"]
            for day in metrics.daily_usage_metric(rows, model_id, metric_name)
        }
        for metric_name, label in (
            ("InputTokenCount", "Input tokens"),
            ("OutputTokenCount", "Output tokens"),
        )
    }
    dates = sorted(set(daily["Input tokens"]) | set(daily["Output tokens"]))
    chart(
        [
            {
                "Date": date,
                **{label: chart_number(values.get(date)) for label, values in daily.items()},
            }
            for date in dates
        ],
        "Date",
        ["Input tokens", "Output tokens"],
        key="usage:bedrock-daily",
        unit="Tokens",
    )
    st.caption(f"Tokens per UTC day for {model_id}. Calls are in the table above.")


def credits_and_usage_panel(selected: list[dict], currency: str) -> None:
    """Show what credits hide: cost by charge category, and usage cost before credits.

    Credits are separate negative rows in FOCUS, so totals net of credits can be near
    zero while the usage underneath has a real cost.
    """
    with st.container(border=True):
        st.subheader(f"Cost by charge category · {currency}", anchor=False)
        st.caption(
            "FOCUS ChargeCategory: Usage, Purchase, Tax, Credit or Adjustment. Credits are "
            "separate rows with negative amounts; the totals above are net of them."
        )
        st.dataframe(
            [
                {
                    **row,
                    "Billed cost": amount(row["Billed cost"], currency),
                    "Effective cost": amount(row["Effective cost"], currency),
                }
                for row in metrics.cost_by_charge_category(selected)
            ],
            hide_index=True,
            alt="Exact billed and effective cost for each provider and charge category",
        )
        st.subheader(f"Usage before credits, by service · {currency}", anchor=False)
        st.caption(
            "Effective cost and list cost of Usage charges only, before Credit rows are "
            "subtracted: what each service costs once credits run out. Largest first. "
            "Google Cloud records free-tier discounts as negative Usage rows, not Credit rows, "
            "so its figures here are already after those discounts."
        )
        usage = sorted(
            metrics.usage_cost_by_service(selected),
            key=lambda row: row["Effective cost"] or 0,
            reverse=True,
        )
        st.dataframe(
            [
                {
                    **row,
                    "Effective cost": amount(row["Effective cost"], currency),
                    "List cost": amount(row["List cost"], currency),
                }
                for row in usage
            ],
            hide_index=True,
            alt="Exact effective and list cost of usage before credits, for each service",
        )


def chart_number(value: Decimal | None) -> float | None:
    """A cost as a float for drawing a chart; exact amounts stay Decimal in the tables."""
    return float(value) if value is not None else None


def currency_rows(snapshot: dict, page: str) -> tuple[list[dict], str]:
    costs = snapshot["costs"]
    currencies = sorted({row["billing_currency"] for row in costs})
    currency = (
        currencies[0]
        if len(currencies) == 1
        else st.selectbox("Billing currency", currencies, key=page + ":currency")
    )
    return [row for row in costs if row["billing_currency"] == currency], currency


def provider_panel(snapshot: dict, page: str) -> None:
    if page == "usage":
        usage_panel(snapshot)
        return
    costs = snapshot["costs"]
    snapshot_label(PROVIDER_COST, snapshot)
    if not costs:
        kpis(
            [
                ("Billed cost", "Not available", "No provider records in this scope."),
                ("Effective cost", "Not available", "No provider records in this scope."),
                ("Provider records", "0", "Imported or downloaded charge records."),
            ]
        )
        st.info(
            "No provider charges are available for this month and source. Missing billing data "
            "does not mean zero cost.",
            title="Provider costs unavailable",
        )
        return
    selected, currency = currency_rows(snapshot, page)
    # DATA FLOW step 10 (both): the calculation. Every figure on this page comes from the
    # provider billing metrics in sunstone/metrics.py, for one currency at a time.
    cost_totals = [
        metrics.billed_cost_total(selected),
        metrics.effective_cost_total(selected),
        metrics.list_cost_total(selected),
    ]
    micro = any(value is not None and 0 < abs(value) < Decimal(".01") for value in cost_totals)
    scale = Decimal(1_000_000) if micro else Decimal(1)
    display_unit = f"micro-{currency}" if micro else currency
    descriptions = [
        "The provider's invoicing basis after applicable credits and discounts.",
        "The provider's cost attributed to usage, including applicable amortization.",
        "Cost at published list prices, before discounts and credits.",
    ]
    kpis(
        [
            (
                name,
                compact_number(value * scale if value is not None else None),
                description + f" Exact total: {amount(value, currency)}.",
            )
            for name, value, description in zip(
                ("Billed cost", "Effective cost", "List cost"),
                cost_totals,
                descriptions,
                strict=True,
            )
        ]
        + [
            (
                "Services",
                str(len({r.get("service_name") for r in selected})),
                "Services represented in these provider records.",
            )
        ]
    )
    st.caption(
        f"Cost totals in {display_unit}"
        + (f" · 1 micro-{currency} = {currency} 0.000001" if micro else "")
        + " · Exact amounts in Service totals and metric help."
    )
    st.subheader(f"Cost by provider · {currency}", anchor=False)
    st.dataframe(
        [
            {
                **row,
                "Billed cost": amount(row["Billed cost"], currency),
                "Effective cost": amount(row["Effective cost"], currency),
            }
            for row in metrics.cost_by_provider(selected)
        ],
        hide_index=True,
        alt="Exact billed and effective cost for each provider",
    )
    credits_and_usage_panel(selected, currency)
    # Charts draw floats; the exact Decimal amounts are in the tables.
    daily = [
        {
            "Date": row["Date"],
            "Billed cost": chart_number(row["Billed cost"]),
            "Effective cost": chart_number(row["Effective cost"]),
        }
        for row in metrics.daily_billed_and_effective_cost(selected)
    ]
    services = [
        {"Service": row["Service"], "Effective cost": chart_number(row["Effective cost"])}
        for row in metrics.effective_cost_by_service(selected)
    ]
    unit = currency
    maximum = max(abs(row["Billed cost"] or 0) for row in daily)
    maximum = max(maximum, max(abs(row["Effective cost"] or 0) for row in daily))
    if 0 < maximum < 0.01:
        unit = "micro-" + currency
        daily = [
            {
                **row,
                **{
                    name: row[name] * 1_000_000 if row[name] is not None else None
                    for name in ("Billed cost", "Effective cost")
                },
            }
            for row in daily
        ]
        services = [
            {
                **row,
                "Effective cost": row["Effective cost"] * 1_000_000
                if row["Effective cost"] is not None
                else None,
            }
            for row in services
        ]
    left, right = st.columns(2)
    with left, st.container(border=True):
        st.subheader("Cost over time", anchor=False)
        chart(daily, "Date", ["Billed cost", "Effective cost"], key=page + ":daily", unit=unit)
        st.caption(
            "Solid blue / circles = billed. Dashed orange / diamonds = effective. Equal values overlap."
        )
    with right, st.container(border=True):
        st.subheader("Cost by service", anchor=False)
        ranked = sorted(services, key=lambda row: row["Effective cost"] or 0, reverse=True)
        chart(
            ranked,
            "Service",
            ["Effective cost"],
            key=page + ":service",
            kind="bar",
            unit=unit,
            horizontal=True,
        )
        st.caption("Ranked by effective cost. Negative credits and refunds are preserved.")
    if unit != currency:
        st.caption(
            f"Chart scale: 1 micro-{currency} = {currency} 0.000001. Exact currency amounts are listed below."
        )
    st.subheader("Service totals", anchor=False)
    totals = [
        {
            **row,
            "Billed cost": amount(row["Billed cost"], currency),
            "Effective cost": amount(row["Effective cost"], currency),
        }
        for row in metrics.cost_by_provider_and_service(selected)
    ]
    st.dataframe(totals, hide_index=True, alt="Exact billed and effective totals for each service")
    with st.expander("What do these costs mean?", expanded=False):
        st.write(
            "Billed cost follows invoicing; effective cost attributes the expense to the usage it "
            "covers. Prepaid commitments can make them differ. Neither is a payment receipt."
        )
        if any(row["provider"] == data.GOOGLE_CLOUD for row in selected):
            st.write(
                "Google's native export currently maps both to cost plus credits. Sunstone displays "
                "those supplied values without inventing amortization or allocating them to "
                "individual runs."
            )
    source_records(selected, "Provider records and ingestion provenance", page + ":records")
    st.caption(f"{len(selected):,} provider records · Invoice month · No per-run allocation")
    st.page_link(
        "app_pages/allocation.py",
        label="Compare allocation methodologies",
        icon=":material/account_tree:",
    )


def meter_groups(rows: list[dict]) -> dict[tuple, list[dict]]:
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (
            row.get("service_name") or "Unknown service",
            row.get("sku_id") or "Unknown SKU",
            row.get("consumed_unit") or "Not reported",
        )
        groups.setdefault(key, []).append(row)
    return groups


def usage_panel(snapshot: dict) -> None:
    rows = snapshot["costs"]
    snapshot_label(
        PROVIDER_USAGE,
        snapshot,
        description=(
            "Provider-reported resource consumption. Application requests come from separate "
            "workload telemetry."
        ),
    )
    groups = meter_groups(rows)
    services = sorted({key[0] for key in groups})
    skus = {row["sku_id"] for row in rows if row.get("sku_id")}
    kpis(
        [
            (
                "Cloud services",
                str(len(services)),
                "Distinct service names in the provider cost-and-usage export, such as Compute "
                "Engine or Cloud Storage.",
            ),
            (
                "SKUs reported",
                str(len(skus)),
                "Distinct provider SKU IDs. A SKU identifies a specific product offering within a "
                "service; for example, model input and output tokens have different SKUs.",
            ),
            (
                "Cost and usage line items",
                str(len(rows)),
                "Rows in the provider export, including charges, credits and adjustments. This is "
                "not a count of requests or a consumption quantity.",
            ),
            (
                "Application requests",
                str(len(snapshot["usage"])) if snapshot["usage"] else "Not available",
                "Observed AI application attempts from workload telemetry; collected "
                "independently of the provider export.",
            ),
        ]
    )
    if not rows:
        st.info(
            "No provider usage records in this source. Application or Cloud Monitoring evidence "
            "may still be available below."
        )
        return
    left, right = st.columns([1, 1.2])
    with left, st.container(border=True):
        st.subheader("Cost and usage line items by service", anchor=False)
        counts = sorted(
            [
                {
                    "Service name": name,
                    "Line items": sum(row.get("service_name") == name for row in rows),
                }
                for name in services
            ],
            key=lambda row: row["Line items"],
            reverse=True,
        )
        chart(
            counts,
            "Service name",
            ["Line items"],
            key="usage:services",
            kind="bar",
            unit="Line items",
            horizontal=True,
        )
        st.caption(
            "A line item is one row of the provider export. These counts describe the dataset; "
            "they do not measure resource consumption or application requests."
        )
    with right, st.container(border=True):
        st.subheader("Consumed quantity by service and SKU", anchor=False)
        meters = []
        for (service, sku, unit), records in sorted(groups.items()):
            known = data.total(row.get("consumed_quantity") for row in records)
            missing = sum(row.get("consumed_quantity") in (None, "") for row in records)
            meters.append(
                {
                    "Provider": records[0].get("provider") or "Not reported",
                    "Service name": service,
                    "SKU ID": sku,
                    "Consumed quantity": quantity_text(known),
                    "Consumed unit": unit,
                    "Rows without quantity": missing,
                }
            )
        st.dataframe(
            meters,
            hide_index=True,
            height=280,
            column_order=[
                "Provider",
                "Service name",
                "Consumed quantity",
                "Consumed unit",
                "SKU ID",
                "Rows without quantity",
            ],
            column_config={
                "SKU ID": st.column_config.TextColumn(
                    help="FOCUS SKU ID: the provider's identifier for a product offering."
                ),
                "Consumed quantity": st.column_config.TextColumn(
                    help="FOCUS Consumed Quantity: the amount used, measured in the consumed unit."
                ),
                "Consumed unit": st.column_config.TextColumn(
                    help="FOCUS Consumed Unit: the provider's unit of consumption, such as bytes, seconds or tokens."
                ),
            },
            alt="FOCUS consumed quantities separated by service name, SKU ID and consumed unit",
        )
        st.caption(
            "Consumed quantity means how much was used, in the consumed unit—for example, bytes, "
            "seconds or tokens. Each service/SKU/unit combination stays separate. Quantity can be "
            "absent or inapplicable to a charge; Rows without quantity counts those line items."
        )
    st.subheader("Consumption over time", anchor=False)
    service = st.selectbox("Service name", services, key="usage:service-filter")
    options = [key for key in sorted(groups) if key[0] == service]

    def label(key):
        record = groups[key][0]
        description = record.get("charge_description") or record.get("ChargeDescription") or key[1]
        return f"{description} · {key[2]} · {key[1]}"

    meter = st.selectbox("SKU and consumed unit", options, format_func=label, key="usage:meter")
    from workloads.dashboard.usage_pricing import usage_cost_chart

    usage_cost_chart(snapshot, groups[meter], tokens=False, unit=meter[2], key="usage:quantity")
    source_records(rows, "Cost and usage line items and source provenance", "usage:records")


def application_panel(snapshot: dict) -> None:
    snapshot_label(APPLICATION_USAGE, snapshot)
    st.subheader("AI application requests", anchor=False)
    rows = snapshot["usage"]
    if not rows:
        st.info(
            "No application request telemetry in this source. This does not mean there was no "
            "provider usage. Collect with usage sync gcp --telemetry."
        )
        return
    df = pd.DataFrame(rows)
    succeeded = df["successful"].astype(str).str.lower().isin(["true", "1", "yes"])
    for name in ("input_tokens", "output_tokens", "latency_ms"):
        df[name] = pd.to_numeric(df.get(name), errors="coerce")
    latency = df["latency_ms"].dropna()
    kpis(
        [
            (
                "Successful / failed",
                f"{succeeded.sum()} / {len(rows) - succeeded.sum()}",
                "Actual observed attempts, including failures.",
            ),
            (
                "Known input tokens",
                amount(data.total(row.get("input_tokens") for row in rows)),
                "Sum of known measurements; missing values are not zero.",
            ),
            (
                "Known output tokens",
                amount(data.total(row.get("output_tokens") for row in rows)),
                "Sum of known measurements; missing values are not zero.",
            ),
            (
                "Median latency",
                f"{latency.median():,.0f} ms" if not latency.empty else "Not available",
                "Median of application-observed model latency measurements.",
            ),
        ]
    )
    df["Time"] = pd.to_datetime(df["occurred_at"], utc=True).dt.floor("h")
    df["Outcome"] = ["Successful" if value else "Failed" for value in succeeded]
    attempts = df.groupby(["Time", "Outcome"]).size().unstack(fill_value=0).reset_index()
    with st.container(border=True):
        st.subheader("Tokens and estimated cost", anchor=False)
        from workloads.dashboard.usage_pricing import usage_cost_chart

        usage_cost_chart(snapshot, rows, tokens=True, unit="Tokens", key="usage:tokens")
    st.subheader("Request outcomes", anchor=False)
    chart(
        attempts,
        "Time",
        [name for name in attempts.columns if name != "Time"],
        key="usage:attempts",
        kind="bar",
        unit="Requests",
        time=True,
    )
    st.caption(
        f"Unknown input counts: {df['input_tokens'].isna().sum()} · Unknown output counts: "
        f"{df['output_tokens'].isna().sum()} · Unknown latency: {df['latency_ms'].isna().sum()}. "
        f"Application observations are not provider charges."
    )
    details = st.expander(
        "Latency and request records", expanded=False, key="usage:requests", on_change="rerun"
    )
    if details.open:
        with details:
            latency_points = (
                df[["occurred_at", "latency_ms"]]
                .dropna()
                .rename(columns={"occurred_at": "Time", "latency_ms": "Model latency"})
            )
            chart(
                latency_points,
                "Time",
                ["Model latency"],
                key="usage:latency",
                kind="scatter",
                unit="ms",
                time=True,
            )
            st.dataframe(
                frame(rows),
                hide_index=True,
                alt="Application request telemetry and source provenance",
            )


def monitoring(audits: list[data.Audit]) -> tuple[data.Audit | None, dict, bytes]:
    audit = next(
        (item for item in audits if (item.directory / "cloud-monitoring.json").is_file()), None
    )
    if not audit:
        return None, {}, b""
    raw = data.evidence(
        audit, "cloud-monitoring.json", audit.report.get("cloud_monitoring", {}).get("sha256")
    )
    return audit, json.loads(raw), raw


def coverage_rows(payload: dict) -> list[dict]:
    from sunstone.gcp_telemetry import METRIC_SPECS

    entries = {entry["metric_type"]: entry for entry in payload.get("metrics", [])}
    rows = []
    for metric, (service, name, unit) in METRIC_SPECS.items():
        entry = entries.get(metric, {})
        status = entry.get("status") or ("FOUND" if entry.get("time_series") else "NOT COLLECTED")
        rows.append(
            {
                "Service": service,
                "Metric": name,
                "Unit": unit,
                "Status": status,
                "Series": len(entry.get("time_series", [])),
            }
        )
    return rows


def telemetry_panel(audits: list[data.Audit], *, compact: bool = False) -> None:
    if compact:
        st.subheader("Cloud Monitoring coverage", anchor=False)
    try:
        audit, payload, raw = monitoring(audits)
    except (OSError, ValueError) as exc:
        st.error(str(exc), title="Could not verify monitoring evidence")
        return
    if not audit:
        data_label(PROVIDER_TELEMETRY)
        st.info(
            "No Cloud Monitoring snapshot for this project and month. Collect with usage sync gcp --telemetry."
        )
        return
    points = data.monitoring_points(payload)
    data_label(
        PROVIDER_TELEMETRY,
        activity_at=latest(points, "Time"),
        pulled_at=audit.report.get("finished_at"),
    )
    coverage = coverage_rows(payload)
    services = list(dict.fromkeys(row["Service"] for row in coverage))
    found = {point["Service"] for point in points}
    issues = [row for row in coverage if row["Status"] in {"ERROR", "TRUNCATED"}]
    issue_count = max(len(issues), len(payload.get("errors", [])))
    if not compact:
        kpis(
            [
                (
                    "Services",
                    f"{len(found)} / {len(services)}",
                    "Services with returned measurements; not a count of all services in GCP.",
                ),
                (
                    "Metrics with data",
                    str(len({p["Metric"] for p in points})),
                    "Distinct collected metrics with data points.",
                ),
                (
                    "Provider series",
                    str(sum(row["Series"] for row in coverage)),
                    "Separate resources and label combinations; not added together.",
                ),
                (
                    "Collection issues",
                    str(issue_count),
                    "Failed or truncated metrics and collection errors. No points and not "
                    "collected are separate states.",
                ),
            ]
        )
    st.caption(
        f"Monitoring snapshot · {when(audit.report.get('finished_at'))} · "
        f"{payload.get('status', 'Unknown status')} · Independent of the provider data source"
    )
    service_summary = []
    for service in services:
        rows = [row for row in coverage if row["Service"] == service]
        available = sum(row["Series"] > 0 for row in rows)
        failures = sum(row["Status"] in {"ERROR", "TRUNCATED"} for row in rows)
        uncollected = sum(row["Status"] == "NOT COLLECTED" for row in rows)
        state = (
            f"{available}/{len(rows)} metrics with data"
            if available
            else "Not collected"
            if uncollected == len(rows)
            else "No points returned"
        )
        if failures:
            state += f" · {failures} issue(s)"
        service_summary.append({"Service": service, "Coverage": state})
    if compact:
        st.dataframe(
            service_summary,
            hide_index=True,
            alt="Monitoring coverage across AI, APIs, Compute, Storage, Pub/Sub and BigQuery",
        )
        st.page_link(
            "app_pages/telemetry.py",
            label="Explore service telemetry",
            icon=":material/monitoring:",
        )
        return
    # Compact status badges leave room for the measurements on the first screen.
    st.caption("Service coverage · metrics with data / selected metrics")
    with st.container(horizontal=True):
        for row in service_summary:
            metrics_for_service = [item for item in coverage if item["Service"] == row["Service"]]
            available = sum(item["Series"] > 0 for item in metrics_for_service)
            failed = any(item["Status"] in {"ERROR", "TRUNCATED"} for item in metrics_for_service)
            state = (
                f"{available}/{len(metrics_for_service)}"
                if available
                else "issue"
                if failed
                else "not collected"
                if row["Coverage"] == "Not collected"
                else "empty"
            )
            st.badge(
                f"{row['Service']} · {state}",
                color="orange" if failed else "green" if available else "gray",
                icon=":material/warning:" if failed else None,
                help=row["Coverage"],
            )
    if payload.get("errors") or issues:
        st.warning(
            "Some monitoring data is incomplete. Review collection issues below before drawing conclusions."
        )
    if not points:
        st.info(
            "No returned monitoring points. Empty results do not establish no usage; collection "
            "errors and uncollected metrics remain distinct."
        )
    else:
        service = (
            st.pills(
                "Show service",
                ["All services", *services],
                default="All services",
                key="telemetry:service",
            )
            or "All services"
        )
        metrics = list(
            dict.fromkeys(
                point["Metric"]
                for point in points
                if service == "All services" or point["Service"] == service
            )
        )
        if not metrics:
            st.info(
                "No measured points for this service in the selected snapshot. See coverage details below."
            )
        for index in range(0, len(metrics), 2):
            for col, metric in zip(st.columns(2), metrics[index : index + 2], strict=False):
                values = [point for point in points if point["Metric"] == metric]
                names = list(dict.fromkeys(point["Series"] for point in values))
                with col, st.container(border=True):
                    st.markdown(f"**{values[0]['Service']} · {values[0]['Name']}**")
                    chosen = names
                    if len(names) > 1:
                        with st.popover(
                            f"Series · {len(names)} available", icon=":material/filter_list:"
                        ):
                            chosen = st.multiselect(
                                "Resource series",
                                names,
                                default=names[:4],
                                key="telemetry:series:" + metric,
                            )
                            st.caption(
                                "Each resource/label series is plotted separately. Select more to "
                                "compare; no series are summed."
                            )
                    selected = pd.DataFrame([p for p in values if p["Series"] in chosen])
                    if selected.empty:
                        st.info("Select at least one series.")
                    else:
                        # Outer join preserves actual observation times, without inventing zeros or forward filling.
                        wide = selected.pivot_table(
                            index="Time", columns="Series", values="Value", aggfunc="first"
                        ).reset_index()
                        chart(
                            wide,
                            "Time",
                            chosen,
                            key="telemetry:metric:" + metric,
                            unit=(
                                "mean "
                                if any(p.get("Distribution count") is not None for p in values)
                                else ""
                            )
                            + values[0]["Unit"],
                            time=True,
                            height=245,
                        )
                    kind = values[0].get("Kind")
                    meaning = (
                        "sampled values"
                        if kind == "GAUGE"
                        else "raw counters"
                        if kind == "CUMULATIVE"
                        else "provider interval values"
                    )
                    st.caption(
                        f"{len(chosen)} of {len(names)} series shown · {meaning}."
                        + (
                            " Distribution means, not percentiles."
                            if any(p.get("Distribution count") is not None for p in values)
                            else ""
                        )
                    )
    details = st.expander(
        "Coverage details, collection issues & raw telemetry",
        expanded=False,
        key="telemetry:details",
        on_change="rerun",
    )
    if details.open:
        with details:
            st.dataframe(
                coverage, hide_index=True, alt="Per-metric collection coverage and statuses"
            )
            st.caption(
                "EMPTY: no points returned. NOT COLLECTED: not requested in this snapshot. "
                "Neither proves no usage. GAUGE samples, DELTA interval values, and CUMULATIVE "
                "counters are never summed across series."
            )
            for error in payload.get("errors", []):
                st.warning(str(error))
            st.dataframe(
                frame(points),
                hide_index=True,
                alt="Raw Cloud Monitoring labels, resources, values and distribution counts",
            )
            st.download_button(
                "Download monitoring JSON",
                raw,
                file_name="cloud-monitoring.json",
                mime="application/json",
                key="telemetry:download",
            )


def audit_panel(audits: list[data.Audit]) -> None:
    details = st.expander(
        "Collection and database ingestion audits",
        expanded=False,
        key="telemetry:audits",
        on_change="rerun",
    )
    if not details.open:
        return
    with details:
        if not audits:
            st.info("No matching audit reports yet. Run a usage or billing command, then refresh.")
            return
        rows = [
            {
                "Collected": when(audit.report.get("started_at")),
                "Command": audit.report.get("command", "legacy audit"),
                "Status": audit.report.get("status"),
                "FOCUS": audit.report.get("focus", {}).get("status"),
                "Database": audit.report.get("database", {}).get("status"),
                "Costs imported": audit.report.get("database", {}).get("cost_ingested", 0),
                "Requests imported": audit.report.get("database", {}).get("usage_ingested", 0),
            }
            for audit in audits
        ]
        st.dataframe(
            rows,
            hide_index=True,
            alt="Collection history; repeated snapshots are not added together",
        )
        selected = st.selectbox(
            "Inspect audit",
            audits,
            format_func=lambda value: (
                f"{when(value.report.get('started_at'))} · {value.report.get('command', 'audit')} "
                f"· {value.report.get('status')}"
            ),
            key="telemetry:audit",
        )
        report = selected.report
        for diagnosis in dict.fromkeys(report.get("diagnoses", [])):
            st.info(str(diagnosis))
        for error in report.get("errors", []):
            st.error(str(error))
        if report.get("billing_tables"):
            st.dataframe(
                frame(report["billing_tables"]),
                hide_index=True,
                alt="Discovered export tables and project/month counts",
            )
        st.json(report, expanded=False)
        st.download_button(
            "Download audit JSON",
            json.dumps(report, indent=2),
            file_name="audit.json",
            mime="application/json",
            key="telemetry:audit-download",
        )
