"""summarize_spend and get_spend_trend against the hand-built fixture. Expected figures are
worked out by hand in tests/sunstone_fixture_data.py."""

from datetime import date

import pytest
from sunstone_fixture_data import COST_LOADED_AT, small_sunstone_data

from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.spend import get_spend_trend, summarize_spend

TODAY = date(2026, 12, 14)


def summary(**inputs):
    return summarize_spend(data=small_sunstone_data(), today=TODAY, **inputs)


def test_last_month_by_provider_is_the_default():
    result = summary()
    answer = result.answer

    assert result.period.label == "November 2026"
    assert result.cost_basis == "EffectiveCost"
    assert result.unit == "USD"
    assert result.as_of == COST_LOADED_AT
    assert answer.total == "220.35"
    assert [(row.group, row.amount, row.share_of_total_percent) for row in answer.rows] == [
        ("AWS", "170.35", 77.3),
        ("Example AI Vendor", "50.00", 22.7),
    ]


def test_the_change_against_the_previous_month():
    answer = summary(period="2026-11").answer

    assert answer.previous_period.label == "October 2026"
    assert (answer.previous_total, answer.change, answer.change_percent) == (
        "150.00",
        "70.35",
        46.9,
    )


def test_a_rise_above_the_threshold_suggests_looking_at_days_services_and_value():
    steps = summary(period="2026-11").next_steps

    assert [step.tool for step in steps] == [
        "get_spend_trend",
        "summarize_spend",
        "quantify_value",
    ]
    assert steps[0].inputs == {"granularity": "day", "period": "2026-11"}


def test_by_team_untagged_spend_is_its_own_row_and_named_in_a_caveat():
    result = summary(period="2026-11", group_by="division")

    assert [(row.group, row.group_id, row.amount) for row in result.answer.rows] == [
        ("Customer Support", "DIV-SUPPORT", "140.25"),
        ("Engineering", "DIV-ENG", "50.00"),
        ("Untagged", None, "30.10"),
    ]
    assert any(caveat.startswith("Untagged spend (30.10 USD") for caveat in result.caveats)


@pytest.mark.parametrize(
    ("scope", "cost_basis", "total"),
    [
        ("ai", "ListCost", "266.00"),
        ("ai", "ContractedCost", "232.00"),
        ("ai", "BilledCost", "220.35"),
        ("ai_and_supporting_cloud", "EffectiveCost", "620.35"),
        ("all_cloud", "EffectiveCost", "645.35"),
    ],
)
def test_each_scope_and_cost_basis(scope, cost_basis, total):
    result = summary(period="2026-11", scope=scope, cost_basis=cost_basis)

    assert result.answer.total == total
    assert result.cost_basis == cost_basis


def test_open_months_and_synthetic_charges_are_named_in_caveats():
    caveats = summary(period="2026-11").caveats

    assert any("Provisional" in caveat and "AWS 2026-11" in caveat for caveat in caveats)
    assert "All of these charges are the example company's synthetic bill." in caveats


def test_the_same_question_in_other_words_has_the_same_result_id():
    assert summary(period="last month").result_id == summary(period="2026-11").result_id
    assert summary(period="2026-11").result_id != summary(period="2026-10").result_id


def test_grouping_by_model_is_refused_with_the_reason():
    with pytest.raises(InputNotUnderstoodError, match="providers bill AI per service"):
        summary(group_by="model")


def test_an_unknown_cost_basis_is_refused_with_the_options():
    with pytest.raises(InputNotUnderstoodError, match="Choose one of: ListCost, ContractedCost"):
        summary(cost_basis="AmortizedCost")


def test_a_trend_by_month_with_no_earlier_data_has_no_change():
    result = get_spend_trend(period="2026-10 to 2026-11", data=small_sunstone_data(), today=TODAY)

    assert [(row.label, row.amount) for row in result.answer.rows] == [
        ("October 2026", "150.00"),
        ("November 2026", "220.35"),
    ]
    assert result.answer.total == "370.35"
    assert (result.answer.previous_total, result.answer.change_percent) == (None, None)


def test_a_weekly_trend_marks_cut_weeks_and_shows_empty_weeks_as_missing():
    result = get_spend_trend(
        period="2026-11", granularity="week", data=small_sunstone_data(), today=TODAY
    )
    rows = result.answer.rows

    assert [row.label for row in rows][:2] == ["2026-W44", "2026-W45"]
    assert [row.is_partial for row in rows] == [True, False, False, False, False, True]
    assert (rows[2].amount, rows[2].charges) == (None, 0)
    assert any("shown as missing, not zero" in caveat for caveat in result.caveats)
    assert 2 <= len(result.next_steps) <= 3
