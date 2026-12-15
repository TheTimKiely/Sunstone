"""Answers Sunstone writes itself, for prompts that Claude shows as written. Spend figures are
the fixture's hand-worked ones (tests/sunstone_fixture_data.py); value figures come from the
example company, whose figures the value service tests check."""

from datetime import date

import pytest
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY
from sunstone_fixture_data import small_sunstone_data

from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.services.fixed_answers import (
    SHOW_AS_WRITTEN,
    ai_spend_answer,
    ask_sunstone_answer,
    value_created_vs_captured_answer,
)
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.value import compare_value_created_to_captured

TODAY = date(2026, 12, 14)


def to_the_cent(amount: float) -> str:
    """The display rule for value figures, written out: -$1,234.50."""
    return ("-" if amount < 0 else "") + "$" + format(abs(amount), ",.2f")


@pytest.fixture(scope="module")
def company():
    return InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY)


def test_last_months_ai_spend_gives_the_exact_amounts_by_provider():
    text = ai_spend_answer(data=small_sunstone_data(), today=TODAY)

    assert text.startswith(SHOW_AS_WRITTEN)
    assert "November 2026" in text
    assert "USD 220.35" in text  # the total, exactly as stored
    assert "| AWS | 170.35 |" in text
    assert "| Example AI Vendor | 50.00 |" in text
    assert "October 2026: USD 150.00" in text
    assert "+70.35" in text and "+46.9%" in text
    assert "Source: Sunstone summarize_spend, result summarize_spend~" in text


def test_a_month_can_be_named():
    text = ai_spend_answer("October 2026", data=small_sunstone_data(), today=TODAY)

    assert "October 2026" in text and "USD 150.00" in text


def test_a_month_sunstone_cannot_read_is_refused_with_examples():
    with pytest.raises(InputNotUnderstoodError, match="whenever"):
        ai_spend_answer("whenever", data=small_sunstone_data(), today=TODAY)


def test_value_created_against_captured_gives_each_team_to_the_cent(company):
    expected = compare_value_created_to_captured(data=company, today=TODAY).answer

    text = value_created_vs_captured_answer(data=company, today=TODAY)

    assert text.startswith(SHOW_AS_WRITTEN)
    assert to_the_cent(expected.value_created_usd) in text
    for team in expected.rows:
        assert f"| {team.team} | {to_the_cent(team.value_created_usd)} |" in text
    assert "never added" in text
    assert "Source: Sunstone compare_value_created_to_captured" in text


def test_a_team_can_be_named_in_everyday_words(company):
    text = value_created_vs_captured_answer("help desk", data=company, today=TODAY)

    assert "| Customer Support |" in text
    assert "| Engineering |" not in text


def test_ask_sunstone_answers_a_matched_question_itself():
    text = ask_sunstone_answer(
        "How much did we spend on AI last month?", data=small_sunstone_data(), today=TODAY
    )

    assert text.startswith(SHOW_AS_WRITTEN)
    assert "USD 220.35" in text
    assert "Source: Sunstone summarize_spend" in text


def test_ask_sunstone_answers_each_topic_of_a_two_part_question(company):
    text = ask_sunstone_answer(
        "How much did we spend on AI last month, and is it worth it?", data=company, today=TODAY
    )

    assert "Source: Sunstone summarize_spend" in text
    assert "Source: Sunstone quantify_value" in text


def test_ask_sunstone_lists_what_it_can_answer_when_nothing_matches():
    text = ask_sunstone_answer("What's the weather?", data=small_sunstone_data(), today=TODAY)

    assert text.startswith(SHOW_AS_WRITTEN)
    assert "What's the weather?" in text
    assert "ai_spend_last_month" in text and "value_created_vs_captured" in text
    assert "Source:" not in text  # nothing was calculated
