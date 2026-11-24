"""Dashboard panels for the ten AI use cases: unit economics and outcome value.

Turns results from value_calculations.py into the shapes the dashboard draws. It calculates
nothing itself, and contains no chart or Streamlit code.
"""

from __future__ import annotations

import pandas as pd
import value_calculations as vc
from ai_value_metrics import PanelData, format_amount

AI_PERIOD_LABEL = "May to October 2026"
COST_TYPE_LABEL = "labor at loaded hourly rates plus AI cost (AI vendor seats and usage)"
GROUP_BY_USE_CASE = "Use case"
GROUP_BY_DIVISION = "Division"
UNIT_ECONOMICS_GROUP_BY_OPTIONS = [GROUP_BY_USE_CASE, GROUP_BY_DIVISION]
SEAT_SPLIT_OPTIONS = {
    "By AI requests": vc.SEAT_SPLIT_BY_REQUESTS,
    "Equal split between the use cases sharing a seat": vc.SEAT_SPLIT_EQUAL,
}


def use_case_label(use_cases: pd.DataFrame) -> pd.Series:
    """ "UC-SUPPORT-01 Ticket reply drafting", keyed by use case ID."""
    return (use_cases["use_case_id"] + " " + use_cases["name"]).set_axis(use_cases["use_case_id"])


def build_unit_economics_panel(
    tables: dict[str, pd.DataFrame], group_by: str, seat_split_method: str
) -> PanelData:
    """Headline value in the unit economics view (saved hours at full cost), by use case or division."""
    headline = vc.headline_values(tables, seat_split_method)
    if group_by == GROUP_BY_DIVISION:
        names = tables["divisions"].set_index("division_id")["division_name"]
        amounts = (
            headline.assign(group=headline["division_id"].map(names))
            .groupby("group", as_index=False)
            .agg(
                amount=("unit_economics_value_usd", "sum"),
                value_view_usd=("value_view_usd", "sum"),
                ai_cost_usd=("ai_cost_usd", "sum"),
            )
        )
    else:
        amounts = headline.rename(columns={"use_case_id": "group"}).assign(
            amount=headline["unit_economics_value_usd"]
        )[["group", "amount", "value_view_usd", "ai_cost_usd", "return_per_ai_dollar", "level"]]
    amounts.insert(
        2, "bar_label", amounts["amount"].map(lambda amount: format_amount(amount, True))
    )
    return PanelData(
        panel_id="unit_economics",
        title=f"Headline value, unit economics view, by {group_by.lower()}",
        amount_label="Headline value, saved hours at full cost (USD)",
        amount_is_dollars=True,
        description=(
            f"Headline value per unit times units, net of AI cost. Cost per unit is {COST_TYPE_LABEL}. "
            f"AI-supported work against the no-AI group in the same months, {AI_PERIOD_LABEL}. "
            f"AI seats split {seat_split_method}."
        ),
        amounts_by_group=amounts,
    )


def unit_economics_table(tables: dict[str, pd.DataFrame], seat_split_method: str) -> pd.DataFrame:
    """Per use case: costs per unit, cost avoided, first-pass rate, margin per unit and return."""
    headline = vc.headline_values(tables, seat_split_method).set_index("use_case_id")
    monthly = vc.monthly_unit_costs(tables, seat_split_method)
    with_ai = monthly[monthly["assignment_group"] == vc.WITH_AI].groupby("use_case_id")
    first_pass = with_ai["first_time_units"].sum() / with_ai["units"].sum()
    methods = with_ai["seat_split_method"].agg(
        lambda values: "; ".join(sorted(set(values) - {""}))
    )
    flags = vc.unprofitable_only_because_of_equal_split(tables).set_index("use_case_id")
    use_cases = tables["use_cases"].set_index("use_case_id")
    table = pd.DataFrame(
        {
            "Use case": use_case_label(tables["use_cases"]),
            "Value unit": use_cases["value_unit"],
            "Units with AI": headline["units_with_ai"].astype(int),
            "Cost per unit with AI (USD)": headline["cost_per_unit_with_ai_usd"],
            "Cost per unit without AI (USD)": headline["cost_per_unit_without_ai_usd"],
            "Cost avoided per unit (USD)": headline["cost_avoided_per_unit_usd"],
            "First-pass rate with AI": first_pass,
            "Margin per unit (USD)": headline["headline_value_per_unit_usd"],
            "Return per AI dollar (value view)": headline["return_per_ai_dollar"],
            "Level": headline["level"],
            "Seat split method": methods,
            "Unprofitable only because of the equal split": flags[
                "unprofitable_only_because_of_equal_split"
            ],
        }
    )
    return table.reset_index(drop=True)


def cost_per_unit_trend(
    tables: dict[str, pd.DataFrame], use_case_id: str, seat_split_method: str
) -> pd.DataFrame:
    """Monthly cost per unit with and without AI for one use case."""
    monthly = vc.monthly_unit_economics(tables, seat_split_method)
    return monthly[monthly["use_case_id"] == use_case_id].sort_values("month")


def outcome_value_table(tables: dict[str, pd.DataFrame], evidence_level: float) -> pd.DataFrame:
    """The five outcome values with their ranges, inclusion decision and credit method."""
    outcomes = vc.outcome_values(tables, evidence_level)
    outcomes.insert(
        1, "use_case", outcomes["use_case_id"].map(use_case_label(tables["use_cases"]))
    )
    return outcomes
