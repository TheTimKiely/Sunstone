"""Every figure the dashboard's calculation modules produce for the example company.

Used twice: scripts/record_metric_core_baseline.py wrote these figures to
tests/data/metric_core_baseline.json before the modules moved into the package, and
tests/test_metric_core_regression.py recomputes them and requires the same JSON text, so the
move cannot change a number the dashboard shows. The example company is synthetic.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_tables import load_input_tables
from sunstone.metric_core import total_cost_of_ai as tca
from sunstone.metric_core import value_calculations as vc

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_COMPANY_DIRECTORY = REPO_ROOT / "tests" / "data" / "example_company"
BASELINE_PATH = REPO_ROOT / "tests" / "data" / "metric_core_baseline.json"


def _plain(value: Any) -> Any:
    """One value as JSON can hold it: numbers as Python numbers, times as ISO text, and a
    missing value (None, NaN or NaT) as null."""
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, np.bool_ | bool):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating | float):
        return None if math.isnan(value) else float(value)
    return value


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return [
        {str(column): _plain(value) for column, value in row.items()}
        for row in frame.to_dict(orient="records")
    ]


def _reruns(reruns: np.ndarray) -> dict[str, float]:
    low, high = vc.range_of_reruns(reruns)
    return {"low": low, "high": high, "mean": float(np.nanmean(reruns))}


def figures(tables: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """The figures, keyed by the function that produced them."""
    work = vc.pieces_of_work(tables)
    work_summary = work.groupby(["use_case_id", "assignment_group"], as_index=False).agg(
        rows=("unit_task_id", "count"),
        pieces=("is_piece", "sum"),
        hands_on_hours=("hands_on_hours", "sum"),
        staff_cost_usd=("staff_cost_usd", "sum"),
        caught_usd=("caught_usd", "sum"),
        ai_usage_cost_usd=("ai_usage_cost_usd", "sum"),
    )
    renewals = vc.effect_on_renewals(tables)
    deals = vc.effect_on_deals(tables)
    return {
        "ai_period_start": _plain(vc.ai_period_start(tables)),
        "ai_period_label": vc.ai_period_label(tables),
        "pieces_of_work_by_use_case_and_group": _records(work_summary),
        "use_case_savings": _records(vc.use_case_savings(tables)),
        "cash_saved_by_month": _records(vc.cash_saved_by_month(tables)),
        "cash_saved": _records(vc.cash_saved(tables).reset_index()),
        "effect_on_renewals": {
            "customers_with_ai": renewals.customers_with_ai,
            "customers_without_ai": renewals.customers_without_ai,
            "pending_renewals": renewals.pending_renewals,
            "renewal_rate_with_ai": renewals.renewal_rate_with_ai,
            "renewal_rate_without_ai": renewals.renewal_rate_without_ai,
            "extra_customers_renewed": renewals.extra_customers_renewed,
            "margin_of_extra_customers_usd": renewals.margin_of_extra_customers_usd,
            "reruns_extra_customers_renewed": _reruns(renewals.reruns_extra_customers_renewed),
            "reruns_margin_of_extra_customers_usd": _reruns(
                renewals.reruns_margin_of_extra_customers_usd
            ),
            "share_of_reruns_agreeing": renewals.share_of_reruns_agreeing,
            "how_sure": renewals.how_sure,
        },
        "effect_on_deals": {
            "deals_with_ai_tools": deals.deals_with_ai_tools,
            "deals_with_no_ai_tool": deals.deals_with_no_ai_tool,
            "win_rate_with_ai_tools": deals.win_rate_with_ai_tools,
            "win_rate_with_no_ai_tool": deals.win_rate_with_no_ai_tool,
            "extra_deals_won": deals.extra_deals_won,
            "margin_per_won_deal_usd": deals.margin_per_won_deal_usd,
            "margin_of_extra_deals_usd": deals.margin_of_extra_deals_usd,
            "reruns_extra_deals_won": _reruns(deals.reruns_extra_deals_won),
            "share_of_reruns_agreeing": deals.share_of_reruns_agreeing,
            "how_sure": deals.how_sure,
        },
        "how_outcomes_are_shared": _records(vc.how_outcomes_are_shared(tables, renewals, deals)),
        "cost_per_piece_by_month": _records(vc.cost_per_piece_by_month(tables)),
        "seat_cost_by_use_case": _records(vc.seat_cost_by_use_case(tables)),
        "total_cost_of_ai": _records(tca.total_cost_of_ai(tables)),
        "total_cost_of_ai_by_use_case": _records(
            vc.total_cost_of_ai_by_use_case(tables).reset_index()
        ),
    }


def figures_of_example_company() -> dict[str, Any]:
    return figures(load_input_tables(EXAMPLE_COMPANY_DIRECTORY))


def as_json_text(figures_by_name: dict[str, Any]) -> str:
    """The figures as the baseline file holds them: floats by repr, so equal text means equal
    numbers."""
    return json.dumps(figures_by_name, indent=1, sort_keys=True) + "\n"
