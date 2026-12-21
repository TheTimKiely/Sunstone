"""The judge's decisions for a case are saved beside it and reused, so a run scores the same way
every time. Every test works on a copy of the sample case; a stand-in plays the judge model."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

from sample_contract_case import copy_sample_case  # noqa: E402
from stand_in_judge import StandInJudgeModel  # noqa: E402

from sunstone.contract_evaluation.cases import (  # noqa: E402
    ContractEvaluationCase,
    load_evaluation_case,
)
from sunstone.contract_evaluation.judge_decisions import (  # noqa: E402
    JUDGE_DECISIONS_FILE,
    InvalidJudgeDecisionsError,
    JudgeAgreement,
    SavedJudgeDecisions,
)
from sunstone.contract_evaluation.scoring import (  # noqa: E402
    DecidedBy,
    WordingMeaning,
    WordingQuestion,
)
from sunstone.contract_evaluation.wording_judge import WordingJudge  # noqa: E402

SUBSCRIPTION, USAGE = "Subscription Fees (AI Assistant Seats)", "Usage Fees (Model API)"
LARGE_INPUT = "Model API - Large model, input tokens"
LARGE_OUTPUT = "Model API - Large model, output tokens"
SEAT_FEES = WordingQuestion("applies_to", "Seat fees", (SUBSCRIPTION, USAGE))


def copy_of_the_sample_case(tmp_path: Path, more_case_toml: str = "") -> ContractEvaluationCase:
    return load_evaluation_case(copy_sample_case(tmp_path, more_case_toml))


@pytest.fixture
def case(tmp_path: Path) -> ContractEvaluationCase:
    return copy_of_the_sample_case(tmp_path)


def decisions_of(
    case: ContractEvaluationCase, model: StandInJudgeModel, digest: str = "6488c96f"
) -> SavedJudgeDecisions:
    return SavedJudgeDecisions.for_case(case, WordingJudge(model, model_digest=digest))


def saved_file(case: ContractEvaluationCase) -> dict:
    return json.loads((case.folder / JUDGE_DECISIONS_FILE).read_text(encoding="utf-8"))


def test_a_decision_is_saved_beside_the_case_with_its_reasons_and_the_judges_build(case):
    model = StandInJudgeModel({"Seat fees": SUBSCRIPTION})

    meaning = decisions_of(case, model).meaning_of(SEAT_FEES, written_by="claude-haiku-5-5")

    assert meaning == WordingMeaning("applies_to", "Seat fees", SUBSCRIPTION, DecidedBy.JUDGE)
    (decision,) = saved_file(case)["decisions"]
    assert decision["field"] == "applies_to"
    assert decision["wording"] == "Seat fees"
    assert decision["same_as"] == SUBSCRIPTION
    assert decision["judge_answers_differed"] is False
    assert decision["judge_model"] == "judge-model:1b"
    assert decision["judge_model_digest"] == "6488c96f"
    assert decision["written_by"] == ["claude-haiku-5-5"]
    assert decision["decided_at_utc"]
    assert [answer["reason"] for answer in decision["answers"]] == ["About Seat fees."] * 2
    assert decision["answers"][1]["reviewed_wordings_as_listed"] == [USAGE, SUBSCRIPTION]


def test_a_saved_decision_is_reused_without_asking_the_judge_again(case):
    decisions_of(case, StandInJudgeModel({"Seat fees": SUBSCRIPTION})).meaning_of(
        SEAT_FEES, written_by="claude-haiku-5-5"
    )
    would_now_say_none = StandInJudgeModel()

    later = decisions_of(case, would_now_say_none)
    meaning = later.meaning_of(SEAT_FEES, written_by="claude-haiku-5-5")

    assert meaning.reviewed_wording == SUBSCRIPTION
    assert would_now_say_none.requests == []
    assert later.new_decisions == 0


def test_a_new_build_of_the_same_judge_model_does_not_change_a_saved_decision(case):
    decisions_of(case, StandInJudgeModel({"Seat fees": SUBSCRIPTION}), digest="first").meaning_of(
        SEAT_FEES, written_by="claude-haiku-5-5"
    )
    rebuilt = StandInJudgeModel()

    meaning = decisions_of(case, rebuilt, digest="second").meaning_of(
        SEAT_FEES, written_by="claude-haiku-5-5"
    )

    assert meaning.reviewed_wording == SUBSCRIPTION
    assert rebuilt.requests == []
    assert saved_file(case)["decisions"][0]["judge_model_digest"] == "first"


def test_another_judge_model_decides_again_and_replaces_the_saved_decision(case):
    decisions_of(case, StandInJudgeModel({"Seat fees": SUBSCRIPTION})).meaning_of(
        SEAT_FEES, written_by="claude-haiku-5-5"
    )
    another = StandInJudgeModel(model="another-model:7b")

    decisions = decisions_of(case, another)
    meaning = decisions.meaning_of(SEAT_FEES, written_by="qwen3.5:9b")

    assert meaning.reviewed_wording is None
    assert len(another.requests) == 2
    assert decisions.new_decisions == 1
    (decision,) = saved_file(case)["decisions"]
    assert decision["judge_model"] == "another-model:7b"
    # The wording itself was written by both models, whichever judge decided it.
    assert decision["written_by"] == ["claude-haiku-5-5", "qwen3.5:9b"]


def test_a_changed_question_is_asked_again(case, tmp_path):
    first = StandInJudgeModel({"Seat fees": SUBSCRIPTION})
    decisions_of(case, first).meaning_of(SEAT_FEES, written_by="claude-haiku-5-5")
    fewer_reviewed_wordings = WordingQuestion("applies_to", "Seat fees", (SUBSCRIPTION,))
    second = StandInJudgeModel({"Seat fees": SUBSCRIPTION})

    decisions_of(case, second).meaning_of(fewer_reviewed_wordings, written_by="claude-haiku-5-5")

    assert len(second.requests) == 1

    with (case.folder / "order_form.md").open("a", encoding="utf-8") as order_form:
        order_form.write("\nAddendum: none.\n")
    changed_contract = load_evaluation_case(case.folder)
    third = StandInJudgeModel({"Seat fees": SUBSCRIPTION})

    decisions_of(changed_contract, third).meaning_of(
        fewer_reviewed_wordings, written_by="claude-haiku-5-5"
    )

    assert len(third.requests) == 1
    assert len(saved_file(case)["decisions"]) == 1


def test_every_model_that_wrote_a_wording_is_recorded(case):
    model = StandInJudgeModel({"Seat fees": SUBSCRIPTION})
    decisions = decisions_of(case, model)

    for written_by in ("qwen3.5:9b", "claude-haiku-5-5", "qwen3.5:9b"):
        decisions.meaning_of(SEAT_FEES, written_by=written_by)

    assert len(model.requests) == 2  # asked once: two orders
    assert saved_file(case)["decisions"][0]["written_by"] == ["claude-haiku-5-5", "qwen3.5:9b"]


def test_answers_that_differed_are_saved_as_none_and_flagged(case):
    always_the_first_listed = StandInJudgeModel(answer=lambda wording, choices: choices[0])

    meaning = decisions_of(case, always_the_first_listed).meaning_of(
        SEAT_FEES, written_by="qwen3.5:9b"
    )

    assert meaning == WordingMeaning(
        "applies_to", "Seat fees", None, DecidedBy.JUDGE, judge_answers_differed=True
    )
    (decision,) = saved_file(case)["decisions"]
    assert decision["same_as"] is None
    assert decision["judge_answers_differed"] is True
    assert [answer["same_as"] for answer in decision["answers"]] == [SUBSCRIPTION, USAGE]


def test_saving_decisions_changes_no_other_file_of_the_case(case):
    def other_files() -> dict[str, str]:
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in case.folder.iterdir()
            if path.name != JUDGE_DECISIONS_FILE
        }

    before = other_files()
    decisions = decisions_of(case, StandInJudgeModel({"Seat fees": SUBSCRIPTION}))

    decisions.meaning_of(SEAT_FEES, written_by="claude-haiku-5-5")
    decisions.reviewed_wordings_mistaken()

    assert other_files() == before
    assert set(before) == {"case.toml", "expected_extraction.json", "order_form.md"}


def test_a_judge_that_tells_every_reviewed_wording_apart_passes_the_check_once(case):
    model = StandInJudgeModel()
    decisions = decisions_of(case, model)

    assert decisions.reviewed_wordings_mistaken() == []
    # The sample has 2 billing names (one other each, so one order: 2 questions), 6 service
    # names (5 others each, in two orders: 12) and 4 units (3 others each, in two orders: 8).
    # Its one vendor name has no other to be mistaken for. 2 + 12 + 8 = 22.
    assert len(model.requests) == 22
    assert len(saved_file(case)["reviewed_wordings_check"]) == 12
    assert decisions.new_decisions == 0

    again = StandInJudgeModel()
    assert decisions_of(case, again).reviewed_wordings_mistaken() == []
    assert again.requests == []


def test_reviewed_wordings_the_judge_takes_for_one_another_are_reported(case):
    lenient = StandInJudgeModel({LARGE_INPUT: LARGE_OUTPUT})

    (mistaken,) = decisions_of(case, lenient).reviewed_wordings_mistaken()

    assert (mistaken.field, mistaken.wording, mistaken.taken_for) == (
        "service_name",
        LARGE_INPUT,
        LARGE_OUTPUT,
    )


def test_the_judge_is_compared_with_the_reviewers_decisions_by_who_wrote_each_wording(tmp_path):
    case = copy_of_the_sample_case(
        tmp_path,
        f"""
[[accepted_wordings]]
field = "applies_to"
reviewed = "{USAGE}"
accepted = ["Model API usage fees", "API fees"]

[[rejected_wordings]]
field = "applies_to"
rejected = ["all fees"]
""",
    )
    # The judge is right about the first, wrong about the second, and too lenient on the third.
    model = StandInJudgeModel({"Model API usage fees": USAGE, "all fees": SUBSCRIPTION})
    decisions = decisions_of(case, model)
    for wording, written_by in (
        ("Model API usage fees", "claude-haiku-5-5"),
        ("Model API usage fees", "qwen3.5:9b"),
        ("API fees", "qwen3.5:9b"),
        ("all fees", "qwen3.5:9b"),
        ("Seat fees", "qwen3.5:9b"),  # the reviewer has not decided this one
    ):
        question = WordingQuestion("applies_to", wording, (SUBSCRIPTION, USAGE))
        decisions.meaning_of(question, written_by=written_by)

    assert decisions.agreement_with_reviewer() == {
        "claude-haiku-5-5": JudgeAgreement(agreed=1, decided=1),
        "qwen3.5:9b": JudgeAgreement(agreed=1, decided=3),
    }


def test_no_decision_by_the_reviewer_means_nothing_to_compare(case):
    decisions = decisions_of(case, StandInJudgeModel())
    decisions.meaning_of(SEAT_FEES, written_by="qwen3.5:9b")

    assert decisions.agreement_with_reviewer() == {}


@pytest.mark.parametrize("content", ["not JSON", '{"format_version": 99, "decisions": []}'])
def test_a_decisions_file_that_cannot_be_read_is_an_error_and_is_left_alone(case, content):
    path = case.folder / JUDGE_DECISIONS_FILE
    path.write_text(content, encoding="utf-8")

    with pytest.raises(InvalidJudgeDecisionsError, match=JUDGE_DECISIONS_FILE):
        decisions_of(case, StandInJudgeModel())

    assert path.read_text(encoding="utf-8") == content
