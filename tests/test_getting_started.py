"""get_started: the four paths, with the best match for the user's goal first."""

from sunstone.services.getting_started import FOUR_PATHS, SERVER_INSTRUCTIONS, get_started

PATH_NAMES = ["Investigate spend", "Value creation", "Value capture", "Decide"]


def test_with_no_goal_it_returns_the_four_paths_in_order():
    result = get_started()

    assert [row.name for row in result.answer.rows] == PATH_NAMES
    assert result.answer.goal_matched_a_path is False
    for row in result.answer.rows:
        assert len(row.example_questions) >= 2
        assert row.tools


def test_roi_and_payback_lead_to_value_creation():
    for goal in ("what's the ROI on our AI?", "is it worth it", "what's the payback"):
        assert get_started(goal).answer.rows[0].name == "Value creation"


def test_budget_words_lead_to_value_capture():
    for goal in ("are the savings real?", "did it hit the budget"):
        assert get_started(goal).answer.rows[0].name == "Value capture"


def test_a_bill_question_leads_to_investigate_spend():
    assert get_started("why did last month's AI bill jump?").answer.rows[0].name == (
        "Investigate spend"
    )


def test_its_next_steps_are_the_best_paths_example_questions():
    result = get_started("is it worth it")

    assert 2 <= len(result.next_steps) <= 3
    assert result.next_steps[0].tool in FOUR_PATHS[1].tools


def test_the_instructions_are_the_briefs_text():
    assert SERVER_INSTRUCTIONS.startswith(
        "Sunstone answers questions about AI spend and AI value."
    )
    assert '"ROI", "is it worth it" and "payback"' in SERVER_INSTRUCTIONS
