"""On-demand estimates, visibly separate from reported financial totals."""

import os
from pathlib import Path

import streamlit as st

from sunstone.estimates import provider_estimates, token_estimates
from sunstone.pricing import PRICE_ROOT, load_catalog, read_catalog, timestamp
from workloads.dashboard import economics_data as data
from workloads.dashboard.data_labels import ESTIMATED_COST, data_label, latest
from workloads.dashboard.presentation import amount, chart, compact_number, frame, kpis


@st.cache_data(ttl=60, max_entries=8)
def catalog_data(project: str, period: str, currency: str, root: str, source: str) -> dict:
    return (
        read_catalog(project, period, currency)
        if source == "PostgreSQL imports"
        else load_catalog(project, period, currency, Path(root))
    )


def estimates_panel(
    snapshot: dict, project: str, period: str, page: str, *, tokens: bool = True
) -> None:
    if page != "estimates":
        st.subheader("Estimated costs · public list prices", anchor=False)
    currencies = sorted({r["billing_currency"] for r in snapshot["costs"]} | {"USD"})
    currency = currencies[0]
    if len(currencies) > 1:
        with st.sidebar:
            currency = st.selectbox(
                "Estimate currency",
                currencies,
                index=currencies.index("USD"),
                key=page + ":estimate-currency",
            )
    activity_at = (
        latest(snapshot["usage"], "occurred_at")
        if tokens
        else latest(snapshot["costs"], "charge_period_end", "ChargePeriodEnd")
    )
    try:
        catalog = catalog_data(
            project,
            period,
            currency,
            os.getenv("SUNSTONE_PRICE_DIR", str(PRICE_ROOT)),
            snapshot["source"],
        )
    except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
        data_label(ESTIMATED_COST, activity_at=activity_at)
        st.error(str(exc), title="Could not verify price evidence")
        return
    data_label(ESTIMATED_COST, activity_at=activity_at, prices_at=catalog.get("retrieved_at"))
    if not catalog:
        st.info(
            "No dated price catalog is stored for this month and currency. Retrieve prices with "
            "the command below; missing prices are not zero cost."
        )
        st.code(
            f"sunstone pricing sync gcp --billing-period {period} --currency {currency}",
            language="powershell",
        )
        return
    rated = (
        token_estimates(snapshot["usage"], catalog, currency)
        if tokens
        else provider_estimates(snapshot["costs"], catalog, currency)
    )
    st.caption(
        "Public list prices · "
        + ("AI text model calls" if tokens else "Provider-metered quantities")
        + f" · {catalog['status']}"
    )
    known = [row for row in rated if row["estimate"] is not None]
    total = data.total(row["estimate"] for row in known)
    micro = total is not None and 0 < abs(total) < 1
    factor = 1_000_000 if micro else 1
    unit = "micro-" + currency if micro else currency
    kpis(
        [
            (
                "Known estimate",
                compact_number(total * factor if total is not None else None),
                f"{unit}. Exact: {amount(total, currency)}. This is not a reported charge.",
            ),
            (
                "Priced records",
                f"{len(known)} / {len(rated)}",
                "Only records with complete, compatible price and usage evidence.",
            ),
            (
                "Unpriced records",
                str(len(rated) - len(known)),
                "Missing rates, unsupported tiers, units or usage remain unknown, not zero.",
            ),
        ]
    )
    st.caption(
        f"Estimates in {unit}"
        + (f" · 1 micro-{currency} = {currency} 0.000001" if micro else "")
        + " · Before credits and negotiated discounts. Never added to reported billed/effective cost."
    )
    if tokens:
        st.caption(
            "Uncached text basis; output includes recorded thinking tokens. Pricing assumptions and rate details below."
        )
    if len(known) != len(rated):
        st.warning(
            "Partial estimate: unpriced records are excluded from the known total and charts. "
            "Inspect the calculation details for reasons."
        )
    if known:
        with st.sidebar:
            grouping = (
                (
                    st.segmented_control(
                        "Estimate breakdown",
                        ["Run", "Model"],
                        default="Run",
                        key=page + ":estimate-group",
                    )
                    or "Run"
                )
                if tokens
                else "Service"
            )
        groups, names = {}, {}
        for row in rated:
            day = str(row["time"])[:10]
            groups.setdefault(day, []).append(row)
            name = (
                (row.get("run_id") or "Run not recorded")
                if grouping == "Run"
                else row.get("model")
                if tokens
                else row.get("service")
            )
            names.setdefault(name, []).append(row)

        def numeric(rows):
            value = data.total(r["estimate"] for r in rows if r["estimate"] is not None)
            return float(value * factor) if value is not None else None

        daily = [
            {"Date": day, "Estimated cost": numeric(rows)} for day, rows in sorted(groups.items())
        ]
        breakdown = [
            {grouping: name, "Estimated cost": numeric(rows)} for name, rows in names.items()
        ]
        if grouping == "Run":
            for item in breakdown:
                full_id = item["Run"]
                if full_id != "Run not recorded":
                    item["Run"] = (
                        timestamp(names[full_id][0]["time"]).strftime("%d %b %H:%M")
                        + " · "
                        + full_id[-4:]
                    )
        left, right = st.columns(2)
        with left, st.container(border=True):
            st.markdown("**Estimated cost over time**")
            chart(daily, "Date", ["Estimated cost"], key=page + ":estimate-daily", unit=unit)
        with right, st.container(border=True):
            st.markdown(f"**Estimated cost by {grouping.lower()}**")
            chart(
                breakdown,
                grouping,
                ["Estimated cost"],
                key=page + ":estimate-breakdown",
                unit=unit,
                kind="bar",
                horizontal=True,
            )
    else:
        st.info("No records have a complete price match. No zero-cost estimate has been drawn.")
    details = st.expander(
        "Price catalog and calculation details", key=page + ":price-details", on_change="rerun"
    )
    if details.open:
        with details:
            st.write(f"Exact known total: {amount(total, currency)}")
            st.caption(
                "Quantity × price / base-unit conversion factor, rounded to 12 currency decimal "
                "places per component. Each price applies only inside its saved effective "
                "interval. Token estimates require both input and output prices and measurements."
            )
            if tokens:
                st.caption(
                    "Configured standard global text on-demand calls. Older telemetry without "
                    "cache/modality measurements assumes uncached text. Known cached-content, "
                    "non-text, tool-use, batch/provisioned, or location variants remain unpriced."
                )
            st.dataframe(
                frame(rated),
                hide_index=True,
                alt=(
                    "Per-record estimates, missing-price reasons, component quantities, rates and "
                    "price-version identities"
                ),
            )
            st.dataframe(
                frame(
                    [
                        {
                            k: r[k]
                            for k in (
                                "sku_id",
                                "description",
                                "currency",
                                "valid_from",
                                "valid_to",
                                "usage_unit",
                                "base_unit",
                                "factor",
                                "tiers",
                                "price_version_id",
                            )
                        }
                        for r in catalog["rates"]
                    ]
                ),
                hide_index=True,
                alt="Dated public price versions with pricing-unit conversion and tiers",
            )
            st.caption(
                f"Catalog ID: {catalog['catalog_id']}. Stored prices and source evidence only; "
                f"calculated estimates are not persisted."
            )
            for error in catalog.get("errors", []):
                st.warning(error)
            if catalog.get("missing"):
                st.dataframe(
                    catalog["missing"],
                    hide_index=True,
                    alt="Requested SKU time windows missing from the provider catalog",
                )


def refresh_prices() -> None:
    catalog_data.clear()
