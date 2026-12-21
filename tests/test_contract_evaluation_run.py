"""`sunstone contract evaluate` with stand-in models: what is scored, what it costs, when a run
stops, and what is written. Expected figures are worked out by hand in the comments."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("anthropic")
import anthropic  # noqa: E402
import httpx  # noqa: E402
from sample_contract_case import SAMPLE_CASE, copy_sample_case  # noqa: E402
from stand_in_claude import StandInClaudeClient  # noqa: E402
from stand_in_judge import StandInJudgeModel  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from sunstone import cli  # noqa: E402
from sunstone.config import ModelTokenPrice  # noqa: E402
from sunstone.contract_evaluation.cases import load_evaluation_cases  # noqa: E402
from sunstone.contract_evaluation.costs import ModelCosts  # noqa: E402
from sunstone.contract_evaluation.evaluate_command import results_table  # noqa: E402
from sunstone.contract_evaluation.evaluation_run import (  # noqa: E402
    ContractEvaluationRun,
    ExtractionOutcome,
)
from sunstone.contract_evaluation.judge_decisions import (  # noqa: E402
    JUDGE_DECISIONS_FILE,
    JudgeAgreement,
)
from sunstone.contract_evaluation.wording_judge import (  # noqa: E402
    NONE_OF_THESE,
    JudgeAnswerError,
    WordingJudge,
)
from sunstone.ollama_client import ModelServerError, PromptTooLongError  # noqa: E402
from sunstone.provenance import ProvenanceRun, read_provenance_events  # noqa: E402
from sunstone.structured_answers import ClaudeAnswerClient, TokenCounts  # noqa: E402

REVIEWED = json.loads((SAMPLE_CASE / "expected_extraction.json").read_text(encoding="utf-8"))
# The reviewed answer's fields: 1 vendor, 2 dates, 2 billing terms of 3 fields, 8 prices of
# 7 fields, and 1 term not found. 1 + 2 + 6 + 56 + 1 = 66.
FIELDS = 66


def price(**changes) -> ModelTokenPrice:
    values = {
        "model": "claude-haiku-5-5",
        "input_usd_per_million": Decimal("0.10"),
        "cache_write_usd_per_million": Decimal("0.125"),
        "cache_read_usd_per_million": Decimal("0.01"),
        "output_usd_per_million": Decimal("0.50"),
        "maximum_prompt_tokens": None,
        "source_url": "https://example.test/prices",
        "checked_on": date(2026, 12, 20),
    }
    return ModelTokenPrice(**(values | changes))


UP_TO_100K = price(maximum_prompt_tokens=100_000)
OVER_100K = price(
    input_usd_per_million=Decimal("0.50"),
    cache_write_usd_per_million=Decimal("0.625"),
    cache_read_usd_per_million=Decimal("0.05"),
    output_usd_per_million=Decimal("2.50"),
)
COSTS = ModelCosts("claude-haiku-5-5", (UP_TO_100K, OVER_100K))


@pytest.fixture
def cases(tmp_path: Path):
    """The sample case, on a copy, so no test can touch the reviewed answer."""
    copy_sample_case(tmp_path / "cases")
    return load_evaluation_cases(tmp_path / "cases")


def run_with(
    cases,
    tmp_path: Path,
    answers,
    *,
    repetitions=1,
    cap="1.00",
    costs=COSTS,
    judge=None,
    **client_changes,
):
    client = ClaudeAnswerClient(
        StandInClaudeClient(answers, **client_changes), "claude-haiku-5-5", effort="medium"
    )
    run = ContractEvaluationRun(
        loaded_cases=cases,
        model_name="claude",
        client=client,
        costs=costs,
        repetitions=repetitions,
        maximum_cost_usd=Decimal(cap),
        runs_folder=tmp_path / "runs",
        provenance_run=ProvenanceRun.start(tmp_path / "events.jsonl"),
        judge=judge,
    )
    return run, run.evaluate(model_identity={"model": "claude-haiku-5-5"})


def lines(run: ContractEvaluationRun, name: str) -> list[dict]:
    text = (run.folder / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def wrong_billing_frequency() -> dict:
    """An answer that obeys every rule but gets one billing frequency wrong."""
    answer = copy.deepcopy(REVIEWED)
    answer["billing_terms"][0]["billing_frequency"] = "quarterly"
    return answer


def breaks_a_rule() -> dict:
    answer = copy.deepcopy(REVIEWED)
    answer["contract_period"] = None
    return answer


def api_error() -> Exception:
    request = httpx.Request("POST", "https://api.anthropic.test")
    return anthropic.APIConnectionError(request=request)


# --- costs --------------------------------------------------------------------------------


def test_each_kind_of_token_is_priced_on_its_own():
    # 1,000,000 of each would be 0.50 + 0.625 + 0.05 + 2.50 on the long-prompt prices, so use
    # a short prompt: 10,000 x 0.10 + 20,000 x 0.125 + 30,000 x 0.01 + 4,000 x 0.50, per million
    # = 0.001 + 0.0025 + 0.0003 + 0.002 = 0.0058.
    tokens = TokenCounts(input=10_000, cache_write=20_000, cache_read=30_000, output=4_000)

    assert COSTS.cost_of(tokens) == Decimal("0.0058")


def test_a_prompt_over_the_limit_pays_the_higher_prices_on_every_token():
    # Cached tokens count toward the prompt: 1,000 + 0 + 100,000 is over 100,000.
    # 1,000 x 0.50 + 100,000 x 0.05 + 1,000 x 2.50, per million = 0.0005 + 0.005 + 0.0025.
    tokens = TokenCounts(input=1_000, cache_write=0, cache_read=100_000, output=1_000)

    assert COSTS.cost_of(tokens) == Decimal("0.008")


def test_a_cost_with_an_unreported_token_count_is_unknown():
    assert COSTS.cost_of(TokenCounts(1000, None, None, 200)) is None


def test_a_model_on_the_local_network_has_no_api_cost():
    assert ModelCosts("qwen3.5:9b", None).cost_of(TokenCounts(1000, None, None, 200)) == 0


def test_a_model_without_a_price_is_refused_before_any_call():
    with pytest.raises(ValueError, match="no price for claude-opus-5-5"):
        ModelCosts("claude-opus-5-5", (UP_TO_100K, OVER_100K))


# --- the run ------------------------------------------------------------------------------


def test_a_fully_correct_answer(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [REVIEWED], repetitions=2)

    assert summary.status == "complete"
    assert summary.extractions_scored == 2
    assert summary.field_accuracy == 1
    assert summary.fully_correct == 2
    assert summary.repetitions_fully_correct_by_case == {"CASE-001": 2}
    assert summary.refusal_rate == 0
    # Each stand-in call: 1,000 x 0.10 + 200 x 0.50, per million = 0.0002. Two calls.
    assert summary.total_cost_usd == Decimal("0.0004")
    assert summary.cost_per_fully_correct_extraction_usd == Decimal("0.0002")
    assert summary.total_tokens == TokenCounts(2000, 0, 0, 400)


def test_wrong_fields_lower_the_accuracy(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [wrong_billing_frequency()])

    assert summary.fully_correct == 0
    assert summary.wrong_fields == 1
    assert summary.field_accuracy == Decimal(FIELDS - 1) / FIELDS
    assert summary.accuracy_by_field_type["billing_terms"] == Decimal(5) / 6
    assert summary.accuracy_by_field_type["prices"] == 1
    assert summary.cost_per_fully_correct_extraction_usd is None  # none was fully correct


def test_a_refused_answer_scores_every_field_missing_and_keeps_its_cost(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [breaks_a_rule()])

    result = lines(run, "results.jsonl")[0]
    assert result["outcome"] == ExtractionOutcome.REFUSED
    assert [attempt["number"] for attempt in result["attempts"]] == [1, 2, 3]
    assert "contract_period" in result["attempts"][2]["problems"][0]
    assert summary.refusal_rate == 1
    assert summary.field_accuracy == 0
    assert summary.missing_fields == FIELDS
    assert summary.mean_attempts == 3
    assert summary.total_cost_usd == Decimal("0.0006")  # three calls of 0.0002


def test_an_answer_fixed_on_the_second_attempt_is_not_a_refusal(cases, tmp_path):
    _, summary = run_with(cases, tmp_path, [breaks_a_rule(), REVIEWED])

    assert summary.mean_attempts == 2
    assert summary.refusal_rate == 0
    assert summary.fully_correct == 1


def test_a_cut_off_answer_is_scored_and_paid_for(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [REVIEWED], stop_reason="max_tokens")

    assert lines(run, "results.jsonl")[0]["outcome"] == ExtractionOutcome.CUT_OFF
    assert summary.field_accuracy == 0
    assert summary.total_cost_usd == Decimal("0.0002")


def test_three_failed_calls_in_a_row_stop_the_run_and_keep_what_it_has(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [REVIEWED, api_error()], repetitions=10)

    assert summary.status == "partial"
    assert "3 calls in a row failed" in summary.stopped_because
    assert summary.extractions_scored == 1  # a failed call says nothing about the model
    assert summary.calls_failed == 3
    assert summary.field_accuracy == 1
    assert len(lines(run, "results.jsonl")) == 4


def test_failures_that_are_not_in_a_row_do_not_stop_the_run(cases, tmp_path):
    answers = [api_error(), api_error(), REVIEWED, api_error(), api_error(), REVIEWED]

    _, summary = run_with(cases, tmp_path, answers, repetitions=6)

    assert summary.status == "complete"
    assert summary.calls_failed == 4


def test_a_packet_that_does_not_fit_is_not_scored_as_a_model_error(cases, tmp_path):
    run, summary = run_with(cases, tmp_path, [PromptTooLongError("too long")], repetitions=4)

    assert summary.status == "complete"
    assert summary.extractions_scored == 0
    assert summary.field_accuracy is None
    assert lines(run, "results.jsonl")[0]["outcome"] == ExtractionOutcome.DID_NOT_FIT


def test_a_run_estimated_over_the_cost_limit_makes_no_calls(cases, tmp_path):
    with pytest.raises(ValueError, match="more than the limit"):
        run_with(cases, tmp_path, [REVIEWED], cap="0.0001")

    assert not (tmp_path / "runs").exists()


def test_a_run_stops_before_the_next_extraction_could_pass_the_cost_limit(cases, tmp_path):
    client = ClaudeAnswerClient(StandInClaudeClient([REVIEWED]), "claude-haiku-5-5")
    run = ContractEvaluationRun(
        loaded_cases=cases,
        model_name="claude",
        client=client,
        costs=COSTS,
        repetitions=1,
        maximum_cost_usd=Decimal("1.00"),
        runs_folder=tmp_path / "runs",
        provenance_run=ProvenanceRun.start(tmp_path / "events.jsonl"),
    )
    # Room for the estimate, but not for the most one extraction could cost.
    run.maximum_cost_usd = (run.estimated_cost_usd() + run.most_one_can_cost(cases.cases[0])) / 2

    summary = run.evaluate(model_identity={})

    assert summary.status == "partial"
    assert "cost limit" in summary.stopped_because
    assert client.claude_client.requests == []


def test_an_unexpected_error_is_raised_and_the_results_so_far_are_kept(cases, tmp_path):
    with pytest.raises(KeyError):
        run_with(cases, tmp_path, [REVIEWED, KeyError("a bug")], repetitions=2)

    folder = next((tmp_path / "runs").iterdir())
    saved = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert saved["summary"]["status"] == "partial"
    assert saved["summary"]["extractions_scored"] == 1


def test_the_saved_files_identify_exactly_what_was_run(cases, tmp_path):
    run, _ = run_with(cases, tmp_path, [breaks_a_rule(), REVIEWED])

    saved = json.loads((run.folder / "run.json").read_text(encoding="utf-8"))
    for name in ("responses.jsonl", "results.jsonl"):
        content = (run.folder / name).read_bytes()
        assert saved["files"][name]["sha256"] == hashlib.sha256(content).hexdigest()
    case = saved["cases"][0]
    order_form = hashlib.sha256((SAMPLE_CASE / "order_form.md").read_bytes()).hexdigest()
    assert case["file_sha256"]["order_form.md"] == order_form
    assert saved["prices"][0]["source_url"] == "https://example.test/prices"
    assert saved["cost_evidence_class"] == "CALCULATED"
    assert saved["git_commit"]
    assert saved["schema_sha256"] and saved["system_prompt_sha256"]
    replies = lines(run, "responses.jsonl")
    assert [reply["attempt"] for reply in replies] == [1, 2]
    assert json.loads(replies[1]["reply"]["content"][0]["text"]) == REVIEWED


# --- names and units by meaning -----------------------------------------------------------

SUBSCRIPTION, USAGE = "Subscription Fees (AI Assistant Seats)", "Usage Fees (Model API)"
SEATS_RENAMED, USAGE_RENAMED = "AI Assistant Seats (Subscription Fees)", "Model API usage fees"
THE_SAME_FEES = {SEATS_RENAMED: SUBSCRIPTION, USAGE_RENAMED: USAGE}


def both_billing_terms_renamed() -> dict:
    """Every value right, with both billing terms named in other words."""
    answer = copy.deepcopy(REVIEWED)
    answer["billing_terms"][0]["applies_to"] = SEATS_RENAMED
    answer["billing_terms"][1]["applies_to"] = USAGE_RENAMED
    return answer


def judge_that_says(same_as=None, **changes) -> WordingJudge:
    return WordingJudge(StandInJudgeModel(same_as, **changes), model_digest="6488c96f")


def cases_with(tmp_path: Path, more_case_toml: str):
    """The sample case, on a copy, with the reviewer's own decisions added to case.toml."""
    copy_sample_case(tmp_path / "cases", more_case_toml)
    return load_evaluation_cases(tmp_path / "cases")


def test_without_a_judge_a_name_counts_only_when_worded_the_same(cases, tmp_path):
    _, summary = run_with(cases, tmp_path, [both_billing_terms_renamed()])

    # Neither billing term pairs by its wording, and both are monthly and net 30, so their
    # 3 fields each are missing and extra: 66 - 6 = 60 correct of 66 + 6 = 72 fields.
    assert summary.field_accuracy == Decimal(60) / 72
    assert summary.field_accuracy_by_exact_wording == Decimal(60) / 72
    assert (summary.missing_fields, summary.extra_fields) == (6, 6)
    assert summary.judge is None


def test_names_the_judge_says_mean_the_reviewed_ones_are_correct_by_meaning(cases, tmp_path):
    judge = judge_that_says(THE_SAME_FEES)

    run, summary = run_with(cases, tmp_path, [both_billing_terms_renamed()], judge=judge)

    assert summary.field_accuracy == 1
    assert (summary.correct_fields, summary.fields) == (FIELDS, FIELDS)
    assert summary.fully_correct == 1
    assert summary.field_accuracy_by_exact_wording == Decimal(60) / 72
    assert (summary.correct_fields_by_exact_wording, summary.fields_by_exact_wording) == (60, 72)
    assert summary.fields_decided_by_judge == 2
    assert summary.fields_the_judge_decided_are_the_same == 2
    assert summary.fields_decided_by_reviewer == 0
    assert summary.judge.model == "judge-model:1b"
    assert summary.judge.model_digest == "6488c96f"
    assert not summary.judge.is_the_model_measured
    assert summary.judge.new_decisions == 2
    assert summary.judge.wordings_its_answers_differed_on == ()
    assert summary.judge.reviewed_wordings_mistaken == ()
    assert summary.judge.agreement_with_reviewer == {}


def test_a_second_run_reuses_the_saved_decisions(cases, tmp_path):
    run_with(cases, tmp_path, [both_billing_terms_renamed()], judge=judge_that_says(THE_SAME_FEES))
    would_now_say_none = StandInJudgeModel()

    _, summary = run_with(
        cases,
        tmp_path,
        [both_billing_terms_renamed()],
        judge=WordingJudge(would_now_say_none, model_digest="6488c96f"),
    )

    assert summary.field_accuracy == 1
    assert summary.judge.new_decisions == 0
    assert would_now_say_none.requests == []


def test_a_name_the_judge_is_of_two_minds_about_counts_as_different_and_is_listed(cases, tmp_path):
    always_the_first_listed = judge_that_says(answer=lambda wording, choices: choices[0])

    _, summary = run_with(
        cases, tmp_path, [both_billing_terms_renamed()], judge=always_the_first_listed
    )

    assert summary.field_accuracy == Decimal(60) / 72
    assert summary.fields_decided_by_judge == 0  # no term paired, so no name was compared
    assert summary.judge.wordings_its_answers_differed_on == (
        f"CASE-001 applies_to: {SEATS_RENAMED!r}",
        f"CASE-001 applies_to: {USAGE_RENAMED!r}",
    )


@pytest.mark.parametrize(
    "failure",
    [
        ModelServerError("http://judge.test:11434/api/chat did not answer"),
        PromptTooLongError("The question is longer than the judge's context."),
        JudgeAnswerError("The judge's answer was cut off."),
    ],
)
def test_a_judge_that_fails_during_a_run_stops_it_and_the_answer_stays_paid_for(
    cases, tmp_path, caplog, failure
):
    def fails_on_the_models_wording(wording: str, choices: list[str]) -> str:
        if wording == SEATS_RENAMED:
            raise failure
        return NONE_OF_THESE  # the check of the reviewed wordings, before the run

    run, summary = run_with(
        cases,
        tmp_path,
        [both_billing_terms_renamed()],
        repetitions=3,
        judge=judge_that_says(answer=fails_on_the_models_wording),
    )

    assert summary.status == "partial"
    assert "the judge failed" in summary.stopped_because
    assert str(failure) in summary.stopped_because
    assert summary.extractions_scored == 0  # the answer could not be scored
    assert summary.field_accuracy is None
    # The model answered once and that answer is paid for: 1,000 x 0.10 + 200 x 0.50, per
    # million. No second extraction was started.
    assert summary.total_cost_usd == Decimal("0.0002")
    assert summary.total_tokens == TokenCounts(1000, 0, 0, 200)
    assert len(lines(run, "responses.jsonl")) == 1
    [result] = lines(run, "results.jsonl")
    assert result["outcome"] == ExtractionOutcome.JUDGE_FAILED
    assert result["score"] is None
    assert type(failure).__name__ in result["error"]
    assert result["extraction"]["billing_terms"][0]["applies_to"] == SEATS_RENAMED
    assert any(record.exc_info for record in caplog.records)  # the stack trace is logged


def test_the_reviewers_decisions_win_and_show_how_often_the_judge_agrees(tmp_path):
    cases = cases_with(
        tmp_path,
        f"""
[[accepted_wordings]]
field = "applies_to"
reviewed = "{USAGE}"
accepted = ["{USAGE_RENAMED}"]

[[rejected_wordings]]
field = "applies_to"
rejected = ["{SEATS_RENAMED}"]
""",
    )

    _, summary = run_with(
        cases, tmp_path, [both_billing_terms_renamed()], judge=judge_that_says(THE_SAME_FEES)
    )

    # The usage term pairs by the wording the reviewer accepted. The other name was rejected,
    # so its term pairs only as the one left over, and its name is wrong: 65 of 66.
    assert (summary.correct_fields, summary.wrong_fields, summary.fields) == (65, 1, FIELDS)
    assert summary.fields_decided_by_reviewer == 2
    assert summary.fields_decided_by_judge == 0
    assert summary.judge.agreement_with_reviewer == {
        "claude-haiku-5-5": JudgeAgreement(agreed=1, decided=2)
    }


def test_a_judge_that_is_also_the_model_measured_is_marked(cases, tmp_path):
    judge = judge_that_says(THE_SAME_FEES, model="claude-haiku-5-5")

    _, summary = run_with(cases, tmp_path, [REVIEWED], judge=judge)

    assert summary.judge.is_the_model_measured


def test_reviewed_names_the_judge_takes_for_one_another_are_reported(cases, tmp_path):
    lenient = judge_that_says(
        {"Model API - Large model, input tokens": "Model API - Large model, output tokens"}
    )

    _, summary = run_with(cases, tmp_path, [REVIEWED], judge=lenient)

    assert summary.judge.reviewed_wordings_mistaken == (
        "CASE-001 service_name: 'Model API - Large model, input tokens' taken for "
        "'Model API - Large model, output tokens'",
    )


def test_the_saved_files_show_how_each_name_was_decided(cases, tmp_path):
    run, _ = run_with(
        cases, tmp_path, [both_billing_terms_renamed()], judge=judge_that_says(THE_SAME_FEES)
    )

    result = lines(run, "results.jsonl")[0]
    assert result["wording_meanings"] == [
        {
            "field": "applies_to",
            "model_wording": wording,
            "reviewed_wording": reviewed,
            "decided_by": "judge",
            "judge_answers_differed": False,
        }
        for wording, reviewed in THE_SAME_FEES.items()
    ]
    decided = {score["field"]: score["decided_by"] for score in result["score"]["field_scores"]}
    assert decided[f"billing_terms[{USAGE}].applies_to"] == "judge"
    assert decided[f"billing_terms[{USAGE}].billing_frequency"] is None
    assert result["by_exact_wording"] == {"correct": 60, "fields": 72}

    saved = json.loads((run.folder / "run.json").read_text(encoding="utf-8"))
    decisions_file = cases.cases[0].folder / JUDGE_DECISIONS_FILE
    assert saved["judge"]["model"] == "judge-model:1b"
    assert saved["judge"]["model_digest"] == "6488c96f"
    assert len(saved["judge"]["instructions_sha256"]) == 64
    assert saved["judge"]["decisions_files"]["CASE-001"]["sha256"] == (
        hashlib.sha256(decisions_file.read_bytes()).hexdigest()
    )


def test_the_results_table_leads_with_meaning_and_shows_exact_wording_and_the_judge(tmp_path):
    cases = cases_with(
        tmp_path,
        f"""
[[accepted_wordings]]
field = "applies_to"
reviewed = "{USAGE}"
accepted = ["{USAGE_RENAMED}"]
""",
    )
    judge = judge_that_says(THE_SAME_FEES, model="claude-haiku-5-5")

    _, summary = run_with(cases, tmp_path, [both_billing_terms_renamed()], judge=judge)
    table = with_single_spaces(results_table(summary))

    # The reviewer accepted one name and the judge the other, so all 66 fields are correct. By
    # exact wording neither billing term pairs: 60 of 72, which is 83.3%.
    assert "Fields correct, by meaning 100.0% (66 of 66)\n" in table
    assert "Fields correct, by exact wording 83.3% (60 of 72)\n" in table
    assert "Names and units the judge decided 1 (1 the same, 0 different)\n" in table
    assert "Names and units you decided 1\n" in table
    assert "Judge claude-haiku-5-5 (build 6488c96f)\n" in table
    assert "The judge is also the model measured here" in table
    assert "agreed with your decision on 1 of 1 names and units" in table


def test_the_results_table_says_when_no_judge_was_used(cases, tmp_path):
    _, summary = run_with(cases, tmp_path, [REVIEWED])

    table = with_single_spaces(results_table(summary))

    assert "Judge none" in table
    assert "Names and units the judge decided" not in table


def with_single_spaces(table: str) -> str:
    """The table without its column padding, so a test does not depend on the widest label."""
    return re.sub(" +", " ", table)


# --- the provenance log -------------------------------------------------------------------


def test_a_score_is_traced_back_to_the_calls_and_the_contracts_checksum(cases, tmp_path):
    # The first answer breaks a rule, so the one extraction takes two calls.
    run, _ = run_with(cases, tmp_path, [breaks_a_rule(), REVIEWED], judge=no_wordings_to_judge())

    events = {event.event_id: event for event in read_provenance_events(tmp_path / "events.jsonl")}
    [result] = lines(run, "results.jsonl")
    score = events[result["score_event_id"]]
    [extraction] = [events[event_id] for event_id in score.inputs]
    calls = [events[event_id] for event_id in extraction.inputs]
    order_form = (tmp_path / "cases" / SAMPLE_CASE.name / "order_form.md").read_bytes()

    assert score.event_type == "calculation"
    assert score.request_parameters["CorrectFields"] == FIELDS
    assert extraction.event_type == "transformation"
    assert [(call.event_type, call.provider) for call in calls] == [
        ("api_request", "anthropic"),
        ("api_request", "anthropic"),
    ]
    assert calls[0].request_parameters["OutputTokens"] == 200
    assert extraction.request_parameters["ContractSha256"] == {
        "order_form.md": hashlib.sha256(order_form).hexdigest()
    }
    assert {event.run_id for event in events.values()} == {run.run_id}


def test_the_results_files_event_names_the_scores_in_it(cases, tmp_path):
    run, _ = run_with(cases, tmp_path, [REVIEWED], repetitions=2)

    [written] = [
        event
        for event in read_provenance_events(tmp_path / "events.jsonl")
        if event.event_type == "file_generation"
    ]

    results = lines(run, "results.jsonl")
    assert list(written.inputs) == [result["score_event_id"] for result in results]
    content = (run.folder / "results.jsonl").read_bytes()
    assert written.sha256 == hashlib.sha256(content).hexdigest()


def test_a_failed_call_is_recorded_as_a_failure_with_its_error(cases, tmp_path):
    run_with(cases, tmp_path, [api_error(), REVIEWED], repetitions=2)

    calls = [
        event
        for event in read_provenance_events(tmp_path / "events.jsonl")
        if event.event_type == "api_request"
    ]

    assert [call.status for call in calls] == ["failure", "success"]
    assert "APIConnectionError" in calls[0].error_message


def test_events_never_hold_the_contract_or_the_answer(cases, tmp_path):
    run_with(cases, tmp_path, [REVIEWED], judge=no_wordings_to_judge())

    log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")

    assert REVIEWED["service_provider_name"] not in log


def no_wordings_to_judge() -> WordingJudge:
    """A judge for answers that word everything as the reviewed answer does."""
    return WordingJudge(StandInJudgeModel(), model_digest="build-1")


# --- the command --------------------------------------------------------------------------

CONFIG = """
[contract_evaluation]
repetitions = 3
maximum_cost_usd = "1.00"
claude_model = "claude-haiku-5-5"
claude_effort = "medium"
qwen_base_url = "http://qwen.test:11434"
qwen_model = "qwen3.5:9b"
qwen_context_tokens = 32768
qwen_thinking = false
judge_base_url = "http://judge.test:11434"
judge_model = "qwen3.5:9b"
judge_context_tokens = 32768

[[contract_evaluation.prices]]
model = "claude-haiku-5-5"
input_usd_per_million = "0.10"
cache_write_usd_per_million = "0.125"
cache_read_usd_per_million = "0.01"
output_usd_per_million = "0.50"
source_url = "https://example.test/prices"
checked_on = 2026-12-20
"""


def command(tmp_path: Path, *options: str):
    config = tmp_path / "config.toml"
    config.write_text(CONFIG, encoding="utf-8")
    folder = str(tmp_path / "cases")
    return CliRunner().invoke(
        cli.app, ["contract", "evaluate", folder, "--config", str(config), *options]
    )


def test_a_dry_run_shows_the_calls_and_the_cost_and_makes_no_calls(cases, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    result = command(tmp_path, "--model", "claude", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "3 to 9 calls" in result.output  # 1 case x 3 repetitions, 1 to 3 attempts each
    assert "Estimated cost" in result.output
    assert "Judge: qwen3.5:9b at http://judge.test:11434" in result.output


def test_a_run_can_go_without_the_judge(cases, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    result = command(tmp_path, "--model", "claude", "--dry-run", "--no-judge")

    assert result.exit_code == 0, result.output
    assert "Judge: none" in result.output


def test_an_unknown_case_or_model_is_refused(cases, tmp_path):
    unknown_case = command(tmp_path, "--model", "claude", "--case", "CASE-009", "--dry-run")
    unknown_model = command(tmp_path, "--model", "gpt", "--dry-run")

    assert unknown_case.exit_code == 1
    assert "CASE-009" in unknown_case.output
    assert unknown_model.exit_code != 0
