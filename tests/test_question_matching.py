"""Matching a question in the user's words to the Sunstone answers that fit it, with no model:
the topics its phrases name, and the period its words give."""

import pytest

from sunstone.services.question_matching import MatchedQuestion, match_question


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "How much did we spend on AI last month?",
            [MatchedQuestion("summarize_spend", "last month")],
        ),
        (
            "What's our AI bill for October 2026?",
            [MatchedQuestion("summarize_spend", "october 2026")],
        ),
        ("How much did AI cost in 2026-11?", [MatchedQuestion("summarize_spend", "2026-11")]),
        ("Is AI spend rising since launch?", [MatchedQuestion("get_spend_trend", "since launch")]),
        (
            "Show me the trend over the last 3 months",
            [MatchedQuestion("get_spend_trend", "last 3 months")],
        ),
        ("Is AI worth it?", [MatchedQuestion("quantify_value", None)]),
        ("What's our ROI on AI?", [MatchedQuestion("quantify_value", None)]),
        ("Are the savings real?", [MatchedQuestion("compare_value_created_to_captured", None)]),
        ("Did it hit the budget?", [MatchedQuestion("compare_value_created_to_captured", None)]),
        ("Is the data up to date?", [MatchedQuestion("check_data_freshness", None)]),
    ],
)
def test_a_question_is_matched_to_the_answer_its_words_name(question, expected):
    assert match_question(question) == expected


def test_a_question_with_two_topics_gets_both_answers_in_a_fixed_order():
    matched = match_question("How much did we spend on AI last month, and is it worth it?")

    assert matched == [
        MatchedQuestion("summarize_spend", "last month"),
        MatchedQuestion("quantify_value", None),
    ]


def test_value_answers_always_cover_the_whole_ai_period():
    """Value is only calculated over the whole AI period, so a month in the question is not
    passed to it."""
    assert match_question("Was AI worth it last month?") == [
        MatchedQuestion("quantify_value", None)
    ]


@pytest.mark.parametrize("question", ["What's the weather?", "Tell me a joke", "", "   "])
def test_a_question_sunstone_does_not_answer_matches_nothing(question):
    assert match_question(question) == []
