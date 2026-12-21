"""The judge: a model asked which reviewed name or unit, if any, another wording means. A
stand-in plays the model, so these tests show what it is asked and how its answers are used."""

from __future__ import annotations

import pytest

pytest.importorskip("pydantic")

from stand_in_judge import StandInJudgeModel  # noqa: E402

from sunstone.contract_evaluation.scoring import WordingQuestion  # noqa: E402
from sunstone.contract_evaluation.wording_judge import (  # noqa: E402
    JUDGE_INSTRUCTIONS,
    NONE_OF_THESE,
    JudgeAnswerError,
    WordingJudge,
)
from sunstone.structured_answers import StopReason  # noqa: E402

PACKET = '<document file="order_form.md">Standard seats cost $40.00 per user.</document>'
SEATS = WordingQuestion(
    "service_name", "Seats, standard", ("Standard seats", "Developer seats", "Tokens")
)


def test_the_judge_is_asked_twice_with_the_reviewed_wordings_in_opposite_orders():
    model = StandInJudgeModel({"Seats, standard": "Standard seats"})

    decision = WordingJudge(model).decide(PACKET, SEATS)

    assert decision.same_as == "Standard seats"
    assert not decision.answers_differed
    first, second = model.requests
    assert first.choices == ["Standard seats", "Developer seats", "Tokens", NONE_OF_THESE]
    assert second.choices == ["Tokens", "Developer seats", "Standard seats", NONE_OF_THESE]
    assert [answer.same_as for answer in decision.answers] == ["Standard seats"] * 2
    assert [answer.reason for answer in decision.answers] == ["About Seats, standard."] * 2
    assert decision.answers[1].reviewed_wordings_as_listed == (
        "Tokens",
        "Developer seats",
        "Standard seats",
    )


def test_a_wording_that_means_none_of_them_is_decided_as_none():
    decision = WordingJudge(StandInJudgeModel()).decide(PACKET, SEATS)

    assert decision.same_as is None
    assert not decision.answers_differed


def test_answers_that_differ_between_the_two_orders_count_as_none_and_are_flagged():
    always_the_first_listed = StandInJudgeModel(answer=lambda wording, choices: choices[0])

    decision = WordingJudge(always_the_first_listed).decide(PACKET, SEATS)

    assert decision.same_as is None
    assert decision.answers_differed
    assert [answer.same_as for answer in decision.answers] == ["Standard seats", "Tokens"]


def test_one_reviewed_wording_has_only_one_order_so_the_judge_is_asked_once():
    model = StandInJudgeModel({"seat per month": "user per month"})
    unit = WordingQuestion("pricing_unit", "seat per month", ("user per month",))

    decision = WordingJudge(model).decide(PACKET, unit)

    assert decision.same_as == "user per month"
    assert len(model.requests) == 1
    assert len(decision.answers) == 1


def test_the_judge_reads_the_rules_the_contract_and_the_wordings_and_gives_its_reason_first():
    model = StandInJudgeModel()

    WordingJudge(model).decide(PACKET, SEATS)

    request = model.requests[0]
    assert request.system_prompt == JUDGE_INSTRUCTIONS
    assert PACKET in request.question
    assert "the service or product that a price is for" in request.question
    assert '- "Developer seats"' in request.question
    assert request.wording == "Seats, standard"
    assert list(request.schema["properties"]) == ["reason", "same_as"]
    assert request.schema["required"] == ["reason", "same_as"]


def test_an_answer_that_is_not_one_of_the_choices_is_an_error():
    model = StandInJudgeModel(answer=lambda wording, choices: "Enterprise seats")

    with pytest.raises(JudgeAnswerError, match="Enterprise seats"):
        WordingJudge(model).decide(PACKET, SEATS)


def test_a_cut_off_answer_is_an_error():
    model = StandInJudgeModel(stop_reason=StopReason.CUT_OFF)

    with pytest.raises(JudgeAnswerError, match="cut off"):
        WordingJudge(model).decide(PACKET, SEATS)


def test_a_question_is_the_same_whatever_the_order_and_case_of_the_reviewed_wordings():
    judge = WordingJudge(StandInJudgeModel())
    reordered = WordingQuestion(
        "service_name", "seats,  STANDARD", ("Tokens", "standard seats", "Developer seats")
    )
    other_wording = WordingQuestion("service_name", "Seats", SEATS.reviewed_wordings)
    other_field = WordingQuestion("applies_to", "Seats, standard", SEATS.reviewed_wordings)

    same = judge.question_sha256(PACKET, SEATS)

    assert judge.question_sha256(PACKET, reordered) == same
    assert judge.question_sha256(PACKET + " More.", SEATS) != same
    assert judge.question_sha256(PACKET, other_wording) != same
    assert judge.question_sha256(PACKET, other_field) != same
    another_judge = WordingJudge(StandInJudgeModel(model="another-model:7b"))
    assert another_judge.question_sha256(PACKET, SEATS) != same
