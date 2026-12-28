"""The "Data and evidence" tab of the AI value explorer's real-data view.

The decision-maker panels answer the headline question; this tab shows the evidence beneath
it, for anyone who wants to check a number:

- Data status: is each provider's month current, complete and invoiced? (the checks of
  `sunstone billing check`, without its S3 listing)
- Cost by provider and by charge category, and usage before credits by service: what credits
  hide, and where the money went
- Amazon Bedrock calls and tokens from CloudWatch: measured usage, separate from the bill

Every figure comes from sunstone.metrics and every query from sunstone.reporting, so this
module only lays them out.
"""

from __future__ import annotations

from decimal import Decimal

import pandas as pd
import streamlit as st
from viewer_time import browser_zone, viewer_text

from sunstone import metrics, reporting
from sunstone.billing_status import PROVIDER_LABELS, PROVISIONAL_STATUSES
from sunstone.local_time import configured_zone

PROVIDER_CODES = tuple(PROVIDER_LABELS)  # aws, gcp


@st.cache_data(ttl=60)
def cached_billing_status(billing_period: str) -> list:
    return reporting.read_billing_status(billing_period, PROVIDER_CODES)


@st.cache_data(ttl=60)
def cached_usage_metrics(billing_period: str) -> list[dict] | None:
    return reporting.read_provider_usage_metrics(billing_period)


def amount_text(amount: Decimal | None, currency: str) -> str:
    """An exact amount with its currency, such as "USD 0.036501"; None is "Not reported"."""
    if amount is None:
        return "Not reported"
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{currency} {text}"


def quantity_text(quantity: Decimal | None) -> str:
    """A count of calls or tokens with thousands separators; None is "Not reported"."""
    if quantity is None:
        return "Not reported"
    text = format(quantity, ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def render_evidence_tab(rows: list[dict], billing_period: str, currency: str) -> None:
    """Draw the tab for one billing month's real charges in one currency."""
    st.caption(
        f"The evidence behind the spend figures, billing period {billing_period}, {currency}. "
        "Each table states its cost type."
    )
    render_data_status(billing_period)
    render_where_the_money_went(rows, currency)
    render_bedrock_usage(billing_period)


def render_data_status(billing_period: str) -> None:
    with st.container(border=True):
        st.markdown(f"#### Data status · {billing_period}")
        try:
            statuses = cached_billing_status(billing_period)
        except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
            st.error(str(exc), title="Could not check the loaded billing data")
            return
        if not statuses:
            st.info(f"No provider billing data is loaded for {billing_period}.")
            return

        def time_text(moment) -> str:
            return viewer_text(moment) if moment else "Not available"

        st.dataframe(
            [
                {
                    "Provider": PROVIDER_LABELS.get(status.provider, status.provider),
                    "Status": status.status
                    + (" (provisional)" if status.status in PROVISIONAL_STATUSES else ""),
                    "Data through": time_text(status.data_through),
                    "Loaded": time_text(status.loaded_at),
                    "Loaded from": status.loaded_file_name,
                    "Rows": status.row_count,
                    "Needs attention": "Yes" if status.needs_attention else "No",
                }
                for status in statuses
            ],
            hide_index=True,
        )
        if any(status.needs_attention for status in statuses):
            st.warning("Some loaded data needs attention; see Check details.")
        with st.expander("Check details"):
            for status in statuses:
                st.markdown(f"**{PROVIDER_LABELS.get(status.provider, status.provider)}**")
                st.markdown(
                    "\n".join(
                        f"- {finding.level}: {finding.message}" for finding in status.findings
                    )
                )
        st.caption(
            "Open and Awaiting invoice months can still change. These are the checks of "
            "`sunstone billing check`, except its S3 listing; run the command for that."
        )


def render_where_the_money_went(rows: list[dict], currency: str) -> None:
    # The metrics group by "provider"; show the provider's name rather than its code.
    labelled = [{**row, "provider": row["provider_label"]} for row in rows]
    with st.container(border=True):
        st.markdown(f"#### Cost by provider · {currency}")
        st.dataframe(
            [
                {
                    **row,
                    "Billed cost": amount_text(row["Billed cost"], currency),
                    "Effective cost": amount_text(row["Effective cost"], currency),
                }
                for row in metrics.cost_by_provider(labelled)
            ],
            hide_index=True,
        )
        st.markdown(f"#### Cost by charge category · {currency}")
        st.caption(
            "FOCUS ChargeCategory: Usage, Purchase, Tax, Credit or Adjustment. AWS records "
            "credits as Credit rows; Google Cloud records free-tier discounts as negative Usage rows."
        )
        st.dataframe(
            [
                {
                    **row,
                    "Billed cost": amount_text(row["Billed cost"], currency),
                    "Effective cost": amount_text(row["Effective cost"], currency),
                }
                for row in metrics.cost_by_charge_category(labelled)
            ],
            hide_index=True,
        )
        st.markdown(f"#### Usage before credits, by service · {currency}")
        st.caption(
            "Effective cost and list cost of Usage charges only, before Credit rows: what each "
            "service costs once credits run out. Largest first."
        )
        usage = sorted(
            metrics.usage_cost_by_service(labelled),
            key=lambda row: row["Effective cost"] or 0,
            reverse=True,
        )
        st.dataframe(
            [
                {
                    **row,
                    "Effective cost": amount_text(row["Effective cost"], currency),
                    "List cost": amount_text(row["List cost"], currency),
                }
                for row in usage
            ],
            hide_index=True,
        )


def render_bedrock_usage(billing_period: str) -> None:
    with st.container(border=True):
        st.markdown(f"#### Amazon Bedrock calls and tokens from CloudWatch · {billing_period}")
        try:
            usage_rows = cached_usage_metrics(billing_period)
        except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
            st.error(str(exc), title="Could not read the CloudWatch usage metrics")
            return
        if usage_rows is None:
            st.info(
                "The usage table does not exist yet. Run `sunstone db init`, then "
                f"`sunstone usage download aws --billing-period {billing_period}`."
            )
            return
        if not usage_rows:
            st.info(
                f"No Amazon Bedrock usage is loaded for {billing_period}. Run "
                f"`sunstone usage download aws --billing-period {billing_period}`."
            )
            return
        st.caption(
            "Calls and tokens as AWS's monitoring counted them: measured usage, not cost, and "
            "separate from the bill. The bill meters the same tokens in ConsumedQuantity, in "
            "1000 Tokens, a day or two later."
        )
        totals = metrics.usage_metric_totals_by_model(usage_rows)
        st.dataframe(
            [
                {
                    key: value if key in ("Region", "Model") else quantity_text(value)
                    for key, value in row.items()
                }
                for row in totals
            ],
            hide_index=True,
        )
        # Start on the model with the most tokens, so the chart has something to show.
        models = sorted(
            totals,
            key=lambda row: (row["Input tokens"] or 0) + (row["Output tokens"] or 0),
            reverse=True,
        )
        model_id = st.selectbox(
            "Model", [row["Model"] for row in models], key="evidence-bedrock-model"
        )
        # The rows are hourly, so their days can start at the viewer's midnight.
        zone = configured_zone() or browser_zone()
        daily = {
            label: {
                day["Date"]: float(day["Value"])
                for day in metrics.daily_usage_metric(usage_rows, model_id, metric_name, zone)
            }
            for metric_name, label in (
                ("InputTokenCount", "Input tokens"),
                ("OutputTokenCount", "Output tokens"),
            )
        }
        chart_data = pd.DataFrame(daily).sort_index()
        if chart_data.empty:
            st.caption(f"{model_id} has no token counts this month; its calls are in the table.")
        else:
            st.bar_chart(chart_data, x_label="Day (local time)", y_label="Tokens", stack=False)
            st.caption(
                f"Tokens per day in local time for {model_id}. The billing month starts and ends "
                "at midnight UTC, so its first or last day here can be part of a day."
            )
