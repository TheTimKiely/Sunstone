"""Learning-oriented comparisons of alternative allocation policies."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st

from sunstone.allocation import (
    LEVELS,
    METHODS,
    allocate,
    canonical,
    object_value,
    reconcile_requests,
)
from sunstone.billing.gcp_audit import local_usage, project_usage
from sunstone.config import REPO_ROOT
from workloads.dashboard.allocation_data import (
    allocation_rows,
    cost_label,
    destination_name,
    destination_series,
    destinations,
    freshness,
    money,
    unallocated_percentage,
)
from workloads.dashboard.allocation_sync import sync_saved_evidence
from workloads.dashboard.data_labels import (
    APPLICATION_USAGE,
    PROVIDER_COST,
    RECONCILIATION,
    data_label,
    snapshot_label,
)
from workloads.dashboard.data_labels import (
    format_time as evidence_time,
)
from workloads.dashboard.presentation import frame, kpis


def experiment_usage(snapshot: dict) -> tuple[list[dict], bool]:
    usage = snapshot["usage"]
    roster = {}
    for row in usage:
        metadata = object_value(row.get("metadata") or row.get("metadata_json"))
        run = metadata.get("run_id") or row.get("run_id")
        if run:
            roster.setdefault(run, set()).add(metadata.get("department") or "")
    scope = hashlib.sha256(
        json.dumps(
            [snapshot.get("project"), snapshot.get("period"), snapshot["source"], sorted(roster)]
        ).encode()
    ).hexdigest()[:16]
    key = "allocation:departments:" + scope
    overrides = st.session_state.get(key, {})
    with st.sidebar.expander(
        "Experiment with department assignments",
        expanded=False,
        on_change="rerun",
        key="allocation:assignment-editor",
    ) as editor:
        if editor.open:
            st.caption(
                "Overrides affect telemetry in this browser session only. Provider labels and "
                "stored records stay unchanged."
            )
            if roster:
                rows = [
                    {
                        "Run": run,
                        "Recorded department": ", ".join(
                            sorted(value or "(missing)" for value in departments)
                        ),
                        "Experiment department": overrides.get(run, ""),
                    }
                    for run, departments in sorted(roster.items())
                ]
                edited = st.data_editor(
                    pd.DataFrame(rows),
                    hide_index=True,
                    disabled=["Run", "Recorded department"],
                    key="allocation:department-table:" + scope,
                    alt="Session-only run-to-department assignment experiment",
                )
                if st.button("Apply to this experiment", key="allocation:apply-departments"):
                    overrides = {
                        row["Run"]: canonical(row["Experiment department"], "department")
                        for row in edited.to_dict("records")
                        if row["Experiment department"]
                        and str(row["Experiment department"]).strip()
                    }
                    st.session_state[key] = overrides
                if st.button("Clear assignments", key="allocation:clear-departments"):
                    st.session_state.pop(key, None)
                    st.rerun()
            else:
                st.info("No run IDs in this telemetry source.")
    if not overrides:
        return usage, False
    modified = copy.deepcopy(usage)
    for row in modified:
        metadata = object_value(row.get("metadata") or row.get("metadata_json"))
        run = metadata.get("run_id") or row.get("run_id")
        if run in overrides:
            metadata["department"] = overrides[run]
            row["metadata"] = metadata
    return modified, True


def exported(result: dict) -> dict:
    return {
        **result,
        "destinations": [
            {"destination": target, "amount": value}
            for target, value in result["destinations"].items()
        ],
    }


METHOD_NAMES = {
    "Provider labels": "Request labels (direct)",
    "Usage proportions": "Usage proportions",
}


@st.cache_data(ttl=15, max_entries=8)
def recent_local_usage(root: str, project: str, period: str) -> tuple[dict, list[dict]]:
    report, rows = local_usage(Path(root), project, period)
    return report, project_usage(rows, project)


def sync_controls(project: str, period: str) -> None:
    if st.button(
        "Sync provider charges and telemetry",
        icon=":material/sync:",
        key="allocation:sync",
        help=(
            "Downloads existing GCP evidence and ingests PostgreSQL. BigQuery queries have a "
            "total 256 MiB scan cap. No workload or model calls are executed."
        ),
    ):
        try:
            roots = os.getenv("SUNSTONE_AUDIT_DIRS")
            output = (
                Path(roots.split(os.pathsep)[0])
                if roots
                else REPO_ROOT / "data/local/usage-audits"
            )
            with st.status("Syncing provider charges and telemetry…", expanded=False) as progress:
                report = sync_saved_evidence(
                    project,
                    period,
                    usage_root=Path(
                        os.getenv("SUNSTONE_RUNS_DIR", str(REPO_ROOT / "data/local/gcp-workloads"))
                    ),
                    output_root=output,
                    emit=progress.write,
                )
                progress.update(
                    label="Evidence sync finished",
                    state="error" if report["errors"] else "complete",
                )
            st.session_state["allocation:last-sync"] = {
                "project": project,
                "period": period,
                "status": report["status"],
                "errors": report["errors"],
                "database": report["database"],
                "finished_at": report["finished_at"],
                "report_path": report["report_path"],
            }
            from workloads.dashboard.economics_view import audit_index, imported_data

            audit_index.clear()
            imported_data.clear()
            recent_local_usage.clear()
            st.rerun()
        except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
            st.error(str(exc), title="Evidence sync failed")
    last = st.session_state.get("allocation:last-sync")
    if last and (last["project"], last["period"]) == (project, period):
        message = (
            f"Last sync: {last['status']} · {last['database']['usage_ingested']} telemetry rows "
            f"and {last['database']['cost_ingested']} provider rows ingested. Matching status is "
            f"shown below."
        )
        if last["errors"]:
            st.warning(message + " Some collection steps failed; inspect the audit report.")
        else:
            st.caption(message)
        with st.expander("Last sync details", expanded=False):
            st.write(last["report_path"])
            for error in last["errors"]:
                st.write(error)


def request_bars(rows: list[dict], level: str) -> None:
    table = pd.DataFrame(
        [
            {
                level: row[level],
                "With cost evidence": row["Cost evidenced"],
                "Awaiting cost evidence": row["Pending requests"],
            }
            for row in rows
            if row["destination"] is not None
        ]
    )
    if table.empty:
        return
    options = {
        "animation": False,
        "dataset": {"source": table},
        "tooltip": {"trigger": "axis", "confine": True},
        "legend": {"top": 0, "textStyle": {"fontSize": 15}},
        "grid": {"left": 20, "right": 45, "top": 45, "bottom": 45, "containLabel": True},
        "xAxis": {
            "type": "value",
            "minInterval": 1,
            "name": "Recorded requests",
            "nameLocation": "middle",
            "nameGap": 30,
        },
        "yAxis": {"type": "category", "inverse": True, "axisLabel": {"fontSize": 16}},
        "series": [
            {
                "name": name,
                "type": "bar",
                "stack": "requests",
                "barMaxWidth": 30,
                "encode": {"x": name, "y": level},
                "itemStyle": {"color": color},
                "label": {
                    "show": True,
                    "position": "insideRight",
                    "formatter": "{@" + name + "}",
                    "color": "#FFFFFF",
                    "fontSize": 15,
                    "fontWeight": "bold",
                },
            }
            for name, color in [
                ("With cost evidence", "#0072B2"),
                ("Awaiting cost evidence", "#D55E00"),
            ]
        ],
    }
    st.echarts_chart(
        options,
        height=max(280, len(table) * 45 + 80),
        key="allocation:request-evidence",
        alt=(
            "The same department request counts as the table, split into requests with provider "
            "charge evidence and requests still awaiting evidence"
        ),
    )


def allocation_trend(ledger: list[dict], targets: list[str], factor: int, unit: str) -> None:
    rows = destination_series(ledger, targets, factor)
    if not rows:
        return
    table = pd.DataFrame(rows)
    table["Date"] = pd.to_datetime(table["Date"], utc=True)
    colors = {
        "finance": "#0072B2",
        "hr": "#D55E00",
        "operations": "#009E73",
        "sales": "#7C3AED",
        "it": "#CC79A7",
    }
    palette = ["#0072B2", "#D55E00", "#009E73", "#7C3AED", "#CC79A7", "#A6761D"]
    symbols = ["circle", "diamond", "triangle", "rect", "roundRect"]
    series = []
    for target in [*targets, "Unallocated"]:
        unallocated = target == "Unallocated"
        digest = int(hashlib.sha256(target.encode()).hexdigest()[:8], 16)
        color = "#777777" if unallocated else colors.get(target, palette[digest % len(palette)])
        series.append(
            {
                "name": destination_name(target),
                "type": "line",
                "encode": {"x": "Date", "y": target},
                "connectNulls": False,
                "showSymbol": True,
                "symbolSize": 9,
                "symbol": "emptyCircle" if unallocated else symbols[digest % len(symbols)],
                "itemStyle": {"color": color},
                "lineStyle": {
                    "color": color,
                    "width": 4 if unallocated else 3,
                    "type": "dashed" if unallocated else "solid",
                },
                "z": 5 if unallocated else 2,
            }
        )
    options = {
        "animation": False,
        "useUTC": True,
        "dataset": {"source": table},
        "tooltip": {"trigger": "axis", "confine": True},
        "legend": {"type": "scroll", "top": 0, "textStyle": {"fontSize": 15}},
        "grid": {"left": 15, "right": 25, "top": 55, "bottom": 25, "containLabel": True},
        "xAxis": {"type": "time", "minInterval": 86_400_000, "axisLabel": {"fontSize": 14}},
        "yAxis": {"type": "value", "name": unit, "axisLabel": {"fontSize": 14}},
        "series": series,
    }
    st.echarts_chart(
        options,
        height=330,
        key="allocation:time",
        alt="Daily attributed cost for selected departments and the unallocated remainder; "
        + unit,
    )


def allocation_bars(rows: list[dict], level: str, currency: str) -> None:
    table = pd.DataFrame(
        [
            {
                level: row[level],
                "Cost": float(row["cost"]) if row["cost"] is not None else None,
                "Display cost": cost_label(row, currency),
            }
            for row in rows
        ]
    )
    prefix = "$" if currency == "USD" else currency + " "
    options = {
        "animation": False,
        "dataset": {"source": table},
        "tooltip": {"trigger": "axis", "confine": True},
        "grid": {"left": 20, "right": 145, "top": 35, "bottom": 55, "containLabel": True},
        "xAxis": {
            "type": "value",
            "name": f"Cost assigned ({currency})",
            "nameLocation": "middle",
            "nameGap": 35,
            "splitNumber": 4,
            "axisLabel": {"fontSize": 14, "formatter": prefix + "{value}"},
        },
        "yAxis": {"type": "category", "inverse": True, "axisLabel": {"fontSize": 16}},
        "series": [
            {
                "type": "bar",
                "name": "Cost assigned",
                "encode": {"x": "Cost", "y": level},
                "itemStyle": {"color": "#0072B2"},
                "barMaxWidth": 30,
                "label": {
                    "show": True,
                    "position": "right",
                    "formatter": "{@Display cost}",
                    "fontSize": 15,
                },
            }
        ],
    }
    st.echarts_chart(
        options,
        height=max(280, len(rows) * 45 + 85),
        key="allocation:departments-chart",
        alt=(
            f"Cost assigned in {currency} to each selected department and the unallocated "
            f"remainder; exact dollar amounts labeled"
        ),
    )


def allocation_panel(snapshot: dict) -> None:
    local = []
    if (
        snapshot["source"] != "Synthetic learning example"
        and snapshot.get("project")
        and snapshot.get("period")
    ):
        if st.session_state.get("allocation:refresh"):
            recent_local_usage.clear()
        try:
            report, local = recent_local_usage(
                os.getenv("SUNSTONE_RUNS_DIR", str(REPO_ROOT / "data/local/gcp-workloads")),
                snapshot["project"],
                snapshot["period"],
            )
            if report["errors"]:
                st.warning(
                    "Some local run evidence could not be read. Check the Runs page; no local "
                    "usage was added to allocation."
                )
        except (ValueError, OSError) as exc:
            st.warning(f"Local run status unavailable: {exc}")
    usage, overridden = experiment_usage(snapshot)
    if overridden:
        modified = {row["usage_id"]: row for row in usage}
        local = [modified.get(row["usage_id"], row) for row in local]
    currencies = sorted({row["billing_currency"] for row in snapshot["costs"]}) or ["USD"]
    with st.sidebar.expander("Advanced allocation settings", expanded=False):
        level = st.selectbox("Allocate to", list(LEVELS), key="allocation:level")
        currency = st.selectbox("Allocation currency", currencies, key="allocation:currency")
        services = sorted(
            {row.get("service_name") or "Unknown service" for row in snapshot["costs"]}
        )
        services_scope = (
            snapshot["source"],
            snapshot.get("project"),
            snapshot.get("period"),
            tuple(services),
        )
        if st.session_state.get("allocation:services-scope") != services_scope:
            st.session_state.pop("allocation:services", None)
            st.session_state["allocation:services-scope"] = services_scope
        selected_services = st.multiselect(
            "Provider services", services, default=services, key="allocation:services"
        )
        basis = st.selectbox(
            "Reported cost basis", ["Effective cost", "Billed cost"], key="allocation:basis"
        )
        driver_label = st.selectbox(
            "Proportional driver",
            ["Matching billable tokens", "Request count (proxy)"],
            key="allocation:driver",
        )
        normalize = st.toggle(
            "Normalize to the full pool",
            value=False,
            key="allocation:normalize",
            help="Experimental assumption: observed usage represents the whole charge pool.",
        )
    charges = [
        row
        for row in snapshot["costs"]
        if (row.get("service_name") or "Unknown service") in selected_services
        and row["billing_currency"] == currency
    ]
    try:
        options = destinations(charges, usage, local, level)
    except ValueError as exc:
        st.error(str(exc), title="Could not read attribution identities")
        return
    method_col, department_col = st.columns([1, 2])
    with method_col:
        method = st.selectbox(
            "Allocation method",
            list(METHODS),
            format_func=lambda value: METHOD_NAMES[value],
            key="allocation:method",
        )
    with department_col:
        chosen = st.selectbox(
            "Department",
            ["All departments", *options],
            key="allocation:department",
            format_func=lambda value: (
                value if value == "All departments" else destination_name(value)
            ),
            help=(
                "All departments shows the configured roster plus any other departments found in "
                "real evidence. Unallocated is always included."
            ),
        )
        targets = options if chosen == "All departments" else [chosen]
    st.caption(
        "Request labels: assign a provider charge to its labeled department. Usage proportions: "
        "divide matching provider charges using recorded usage."
    )
    if overridden:
        st.warning(
            "Experiment active: session-only department overrides affect telemetry. Provider labels are unchanged."
        )
    driver = "tokens" if driver_label == "Matching billable tokens" else "requests"
    if normalize or driver == "requests":
        st.warning(
            "The proportional policy assumes observed usage represents the full matched charge "
            "pool. Unknown destinations still retain an unallocated share."
        )
    kwargs = {
        "level": level,
        "currency": currency,
        "field": "effective_cost" if basis == "Effective cost" else "billed_cost",
        "driver": driver,
        "normalize": normalize,
    }
    try:
        results = {name: allocate(charges, usage, method=name, **kwargs) for name in METHODS}
    except (ValueError, ArithmeticError) as exc:
        st.error(str(exc), title="Could not reconcile allocation evidence")
        return
    selected = results[method]
    try:
        reconciliation = reconcile_requests(charges, usage, local, selected)
    except ValueError as exc:
        st.error(str(exc), title="Conflicting request evidence; reconciliation stopped")
        return
    all_requests = [row for row in reconciliation if row["destination"] is not None]
    covered = sum(row["state"] == "EVIDENCED" for row in all_requests)
    waiting = len(all_requests) - covered
    times = freshness(snapshot, reconciliation)
    synthetic = snapshot["source"] == "Synthetic learning example"
    data_label(
        RECONCILIATION,
        activity_at=times["latest_request"],
        charge_at=times["latest_model_charge_end"],
        pulled_at=times["last_pull"],
        synthetic=synthetic,
    )
    if waiting:
        st.warning(
            f"{len(all_requests)} departmental requests recorded. {covered} have matching "
            f"provider charges; {waiting} are pending or unmatched. Their reported cost is "
            f"unknown, not $0.00.",
            title="Usage recorded; provider cost pending",
        )
    elif all_requests:
        st.success(
            f"All {len(all_requests)} departmental requests have matching provider charge "
            f"evidence. Invoice amounts can still be adjusted by the provider."
        )
    has_amounts = selected["source_records"] > selected["missing_amounts"]
    share = unallocated_percentage(selected)
    rows = allocation_rows(selected, usage, local, targets, level, reconciliation)
    st.subheader("Where the cost is allocated", anchor=False)
    display = [
        {
            level: row[level],
            f"Reported cost assigned ({currency})": cost_label(row, currency),
            "Recorded requests": str(row["Recorded requests"])
            if row["Recorded requests"] is not None
            else "—",
            "Cost evidence": f"{row['Cost evidenced']} of {row['Recorded requests']}"
            if row["Recorded requests"]
            else "—",
            "What this means": row["Status"],
        }
        for row in rows
    ]
    st.dataframe(
        display,
        hide_index=True,
        height="content",
        column_config={
            "What this means": st.column_config.TextColumn(width="large"),
            "Recorded requests": st.column_config.TextColumn(
                help="Application usage: requests recorded by our workload."
            ),
            "Cost evidence": st.column_config.TextColumn(
                help="Usage-to-cost reconciliation: requests linked to provider charge evidence."
            ),
            f"Reported cost assigned ({currency})": st.column_config.TextColumn(
                help="Provider-reported cost assigned by the selected method. Pending is unknown, not zero."
            ),
        },
        alt=(
            "Department requests and their linked charge evidence; pending reported costs remain "
            "unknown instead of zero"
        ),
    )
    st.caption(
        "Pending means no usable provider-cost assignment yet. A displayed $0.00 requires actual "
        "linked provider amount evidence. Request counts deduplicate local and imported IDs; "
        "Unallocated is available money with no department assignment."
    )
    if any(row["Pending requests"] for row in rows if row["destination"] is not None):
        snapshot_label(
            APPLICATION_USAGE,
            snapshot,
            description="Workload request counts; charge-match status comes from reconciliation.",
            activity_at=times["latest_request"],
        )
        st.subheader("Which requests are waiting for cost evidence?", anchor=False)
        request_bars(rows, level)
        st.caption(
            "This is a request count, not dollars. It uses exactly the recorded and "
            "cost-evidenced counts in the table above."
        )
    if any(row["cost"] is not None for row in rows if row["destination"] is not None):
        snapshot_label(
            PROVIDER_COST,
            snapshot,
            description="Reported charges assigned using the selected allocation method.",
        )
        st.subheader("Reported cost assigned by department", anchor=False)
        allocation_bars(rows, level, currency)
        st.caption(
            "Only evidenced provider amounts create dollar bars. Pending departments have no "
            "dollar value; partial assignments are labeled partial. Unallocated remains the "
            "available export's remainder."
        )
    elif has_amounts:
        st.info(
            f"No department dollar bars can be drawn yet: no department has an evidenced "
            f"provider-cost assignment. The available export contains "
            f"{money(selected['unallocated'], currency)} unallocated; that is not a measured cost "
            f"for the recent departmental requests. Sync provider charges and telemetry above to "
            f"check for newly exported charges."
        )
    snapshot_label(PROVIDER_COST, snapshot)
    st.subheader("Provider costs currently available", anchor=False)
    kpis(
        [
            (
                "Provider cost reported",
                money(selected["source_total"], currency) if has_amounts else "Not available",
                f"Total {currency} reported by the selected provider export, including signed credits.",
            ),
            (
                "Assigned to departments",
                money(selected["allocated"], currency) if has_amounts else "Not available",
                "Cost currently assigned to all departments by the chosen method.",
            ),
            (
                "Still unallocated",
                money(selected["unallocated"], currency) if has_amounts else "Not available",
                "Reported cost that has not been assigned to a department.",
            ),
            (
                "Unallocated percentage",
                f"{share:.1f}%" if share is not None else "Not available",
                "Unallocated share of absolute provider charge amounts. Uses absolute amounts so "
                "credits cannot cancel missing attribution.",
            ),
        ]
    )
    if has_amounts:
        st.write(
            f"Of the **{money(selected['source_total'], currency)}** reported by the provider, "
            f"**{money(selected['allocated'], currency)}** is assigned and "
            f"**{money(selected['unallocated'], currency)}** remains unallocated."
        )
        if currency == "USD" and 0 < abs(selected["source_total"]) < Decimal("0.01"):
            st.caption("The total reported amount in this view is less than one cent.")
    else:
        st.info(
            "No provider cost is available in this project/month and source. Request activity can "
            "arrive before provider charges."
        )
    st.caption(
        f"All amounts are ordinary {currency}{' dollars' if currency == 'USD' else ''}. These "
        f"totals include all selected provider services and older activity in the month. Request "
        f"readiness refers to the departmental AI requests. The department selector only filters "
        f"rows and charts."
    )
    if selected["missing_amounts"]:
        st.warning(
            f"{selected['missing_amounts']} provider records lack {basis.lower()}; totals and "
            f"percentages cover known amounts only."
        )
    with st.expander(
        "Trace each request to provider charge evidence",
        expanded=False,
        key="allocation:request-trace",
        on_change="rerun",
    ) as trace:
        if trace.open:
            data_label(
                RECONCILIATION,
                activity_at=times["latest_request"],
                charge_at=times["latest_model_charge_end"],
                pulled_at=times["last_pull"],
                synthetic=synthetic,
            )
            st.caption(
                "The latest observed provider window is not a completeness guarantee for earlier "
                "charges. Matching all required input/output meters establishes request evidence, "
                "not final invoice reconciliation."
            )
            st.dataframe(
                frame(
                    [
                        {
                            **row,
                            "time": evidence_time(row["time"]),
                            "latest_model_charge_end": evidence_time(
                                row["latest_model_charge_end"]
                            ),
                        }
                        for row in reconciliation
                        if row["destination"] in targets
                    ]
                ),
                hide_index=True,
                alt=(
                    "Request ID, run ID, telemetry import state, required charge meters, matched "
                    "source charge IDs and explicit reconciliation reason"
                ),
            )
    with st.expander(
        "Cost allocation over time", expanded=False, key="allocation:trend", on_change="rerun"
    ) as trend:
        if trend.open and has_amounts:
            snapshot_label(PROVIDER_COST, snapshot)
            if any(row["cost"] is not None for row in rows if row["destination"] is not None):
                allocation_trend(selected["ledger"], targets, 1, currency)
            else:
                st.info("No department cost trend yet; the request evidence remains pending.")
            st.caption(
                "Daily provider charge dates in UTC. Unallocated is the dashed gray line. "
                "Departments with no attributed charge evidence have no cost line yet."
            )
    with st.expander(
        "How the allocation methods differ",
        expanded=False,
        key="allocation:compare",
        on_change="rerun",
    ) as comparison:
        if comparison.open:
            comparison_rows = [
                {
                    level: destination_name(target) if target else "Unallocated",
                    **{
                        METHOD_NAMES[name]: money(
                            results[name]["destinations"].get(target), currency
                        )
                        if target
                        else money(results[name]["unallocated"], currency)
                        if has_amounts
                        else "Not available"
                        for name in METHODS
                    },
                }
                for target in [*targets, None]
            ]
            st.dataframe(
                comparison_rows,
                hide_index=True,
                alt="Exact ordinary currency assigned to each department by either allocation method",
            )
            st.write(
                "Request labels follow the department on each provider charge. Usage proportions "
                "divide matching charges using recorded usage. If a method lacks the required "
                "label or matching usage, the cost stays unallocated. These are alternative "
                "allocations of the same costs and are never added together."
            )
    details = st.expander(
        "Source charges, allocation evidence & export",
        expanded=False,
        key="allocation:details",
        on_change="rerun",
    )
    if details.open:
        with details:
            st.caption(
                "The ledger and exports contain the full selected provider scope, including "
                "departments hidden by the display filter. Each charge reconciles to its assigned "
                "amounts plus its signed remainder."
            )
            st.dataframe(
                frame(selected["ledger"]),
                hide_index=True,
                alt="Full allocation ledger with source provenance, rules and supporting usage evidence",
            )
            st.download_button(
                "Download selected allocation CSV",
                frame(selected["ledger"]).to_csv(index=False),
                file_name="sunstone-allocation.csv",
                mime="text/csv",
                key="allocation:csv",
            )
            bundle = {
                "scenario": snapshot["source"],
                "experimental_assignments": overridden,
                "project": snapshot.get("project"),
                "period": snapshot.get("period"),
                "services": selected_services,
                "displayed_destinations": targets,
                "selected_method": method,
                "request_reconciliation": reconciliation,
                "freshness": times,
                "alternatives": {name: exported(result) for name, result in results.items()},
            }
            st.download_button(
                "Download both methodologies JSON",
                json.dumps(bundle, default=str, indent=2),
                file_name="sunstone-allocation-comparison.json",
                mime="application/json",
                key="allocation:json",
            )
