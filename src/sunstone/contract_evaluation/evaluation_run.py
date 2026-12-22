"""Run the reviewed contract cases through a model and measure the answers.

`sunstone contract evaluate` runs it. Each case is extracted several times, because models do
not answer the same way every time. Every extraction goes through the same steps as
`sunstone contract extract` (rules, quote check, up to three attempts), then is scored field by
field against the reviewed answer (scoring.py).

Names and units are scored by meaning: a wording that differs from the reviewed one still
counts when the reviewer accepted it in case.toml, or when the judge model says it means the
reviewed one (wording_judge.py). The judge's decisions are saved beside each case and reused
(judge_decisions.py). The score by exact wording is kept beside the score by meaning. Without a
judge, only the reviewer's decisions are added to exact wording.

A run writes one folder, data/local/evals/contract_extraction/<run id>/:

- responses.jsonl: every reply from the model, whole, written as it arrives;
- results.jsonl: each extraction's outcome, field results, how each name and unit was decided,
  tokens, cost and time;
- run.json: the summary, and what identifies the run: the model, its settings, the prompt, the
  schema, the prices, the judge, the Git commit, and the SHA-256 of every case file, of each
  case's judge decisions and of the two files above.

Every call to a model, every extraction and every score is also recorded in the provenance log,
under the run's ID, each naming the steps it was made from. So a score leads back to the calls
and to the contract's SHA-256. stored_runs.py loads the folder into PostgreSQL.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import anthropic
from pydantic import TypeAdapter

from sunstone.config import REPO_ROOT
from sunstone.contract_evaluation.cases import (
    DESCRIPTION_FILE,
    REVIEWED_ANSWER_FILE,
    ContractEvaluationCase,
    LoadedCases,
)
from sunstone.contract_evaluation.costs import ModelCosts
from sunstone.contract_evaluation.judge_decisions import (
    JudgeAgreement,
    MistakenWording,
    SavedJudgeDecisions,
    wording_meanings,
)
from sunstone.contract_evaluation.scoring import (
    CaseScore,
    DecidedBy,
    FieldResult,
    FieldScore,
    FieldType,
    WordingMeaning,
    normalized_wording,
    score_extraction,
    score_refusal,
)
from sunstone.contract_evaluation.wording_judge import JudgeAnswerError, WordingJudge
from sunstone.contract_extraction import (
    MAXIMUM_EXTRACTION_TOKENS,
    SYSTEM_PROMPT,
    contract_packet_message,
    extract_contract,
    read_contract_packet,
)
from sunstone.contract_ontology import ONTOLOGY_VERSION, ContractExtraction
from sunstone.logging_setup import human_size
from sunstone.ollama_client import ModelServerError, PromptTooLongError
from sunstone.provenance import (
    EVALUATION_SOURCE_SYSTEM,
    ProvenanceRun,
    record_file_generation,
)
from sunstone.recorded_model_calls import RecordedModelClient
from sunstone.structured_answers import (
    MAXIMUM_ATTEMPTS,
    AnswerAttempt,
    AnswerCutOffError,
    AnswerDeclinedError,
    AnswerRefusedError,
    StructuredAnswerClient,
    TokenCounts,
    schema_sent_to_the_model,
)

logger = logging.getLogger(__name__)

RESPONSES_FILE = "responses.jsonl"
RESULTS_FILE = "results.jsonl"
RUN_FILE = "run.json"
FAILED_CALLS_IN_A_ROW_THAT_STOP_A_RUN = 3
# With fewer cases than this, a run says little about how a model does on other contracts.
CASES_FOR_A_COMPARISON = 20
# The model could not be asked, so the failure says nothing about its answers.
CALL_ERRORS = (anthropic.APIError, ModelServerError)
# The judge could not be asked, or its answer could not be used.
JUDGE_ERRORS = (ModelServerError, PromptTooLongError, JudgeAnswerError)
# The estimate's text-to-token rate: English and JSON usually have more bytes per token.
BYTES_PER_TOKEN = 3
# What the API adds around the prompt, for the most a call could cost.
TOKENS_ADDED_BY_THE_API = 1_000


class ExtractionOutcome(StrEnum):
    ACCEPTED = "accepted"  # obeyed every rule; its fields may still be wrong
    REFUSED = "refused"  # still broke a rule after the last attempt
    CUT_OFF = "cut_off"  # the answer reached the token limit
    DECLINED = "declined"  # the model would not answer
    DID_NOT_FIT = "did_not_fit"  # the packet is longer than the model's context
    CALL_FAILED = "call_failed"  # the API or server failed
    # The model answered, but the judge failed on one of its names or units: not scored.
    JUDGE_FAILED = "judge_failed"


# The outcomes that measure the model without an accepted answer: every field is missing.
NO_ACCEPTED_ANSWER = (
    ExtractionOutcome.REFUSED,
    ExtractionOutcome.CUT_OFF,
    ExtractionOutcome.DECLINED,
)


@dataclass(frozen=True)
class AttemptResult:
    number: int
    model: str  # as the API named it
    tokens: TokenCounts
    cost_usd: Decimal | None  # None when the API did not report every token count
    seconds: float
    problems: tuple[str, ...]


@dataclass(frozen=True)
class ExactWordingScore:
    """An extraction's score when a name or unit counts only if worded as in the reviewed
    answer. Terms then pair differently, so it has its own number of fields."""

    correct: int
    fields: int


@dataclass(frozen=True)
class ExtractionResult:
    """One extraction of one case."""

    run_id: str
    case_id: str
    repetition: int
    outcome: ExtractionOutcome
    error: str | None  # why there is no accepted answer
    attempts: tuple[AttemptResult, ...]
    score: CaseScore | None  # by meaning; None when the model was not measured
    by_exact_wording: ExactWordingScore | None
    # What the reviewer and the judge decided about this extraction's names and units.
    wording_meanings: tuple[WordingMeaning, ...]
    extraction: ContractExtraction | None
    # The provenance event that calculated the score, or None when there is no score.
    score_event_id: str | None


@dataclass(frozen=True)
class JudgeSummary:
    """The judge model in a run, and what is known about how far to trust it."""

    model: str
    model_digest: str | None  # its exact build, when the server gives one
    # A model can favour its own wording, so a judge that is also the model measured is marked.
    is_the_model_measured: bool
    new_decisions: int  # wordings it was asked about for the first time in this run
    # Wordings it answered differently when asked twice. Each counts as meaning none of the
    # reviewed wordings until the reviewer decides.
    wordings_its_answers_differed_on: tuple[str, ...]
    # Reviewed wordings it took for another reviewed wording: a sign it is too lenient.
    reviewed_wordings_mistaken: tuple[str, ...]
    # How often it decided as the reviewer did, by the model that wrote the wording. Empty
    # until the reviewer has decided a wording that the judge has also decided.
    agreement_with_reviewer: dict[str, JudgeAgreement]


@dataclass(frozen=True)
class RunSummary:
    """A run's totals. A share or mean is None when there is nothing to divide by."""

    status: str  # complete, or partial when the run stopped early
    stopped_because: str | None
    cases: int
    repetitions: int
    too_few_cases_to_compare_models: bool
    extractions_scored: int
    calls_failed: int  # extractions whose call failed: not scored
    packets_that_did_not_fit: int  # not scored
    # Correct fields divided by all fields, over every scored extraction. By meaning: a name
    # or unit also counts when the reviewer or the judge says it means the reviewed one. Every
    # count below is by meaning unless it says otherwise.
    field_accuracy: Decimal | None
    accuracy_by_field_type: dict[str, Decimal]
    fields: int  # correct, wrong, missing and extra
    correct_fields: int
    wrong_fields: int
    missing_fields: int
    extra_fields: int
    # The same when a name or unit counts only if worded as in the reviewed answer.
    field_accuracy_by_exact_wording: Decimal | None
    correct_fields_by_exact_wording: int
    fields_by_exact_wording: int
    # Names and units worded unlike the reviewed answer, by who decided what they mean.
    fields_decided_by_judge: int
    fields_the_judge_decided_are_the_same: int
    fields_decided_by_reviewer: int
    judge: JudgeSummary | None  # None: no judge was used
    fully_correct: int
    share_fully_correct: Decimal | None  # of scored extractions
    repetitions_fully_correct_by_case: dict[str, int]
    refusal_rate: Decimal | None  # refused divided by scored extractions
    cut_off_or_declined: int
    mean_attempts: Decimal | None  # over scored extractions
    total_tokens: TokenCounts  # every answered call; a kind is None when no call reported it
    mean_input_tokens: Decimal | None  # per scored extraction, cached or not
    mean_output_tokens: Decimal | None
    # Every answered call, refused extractions included. None when any call's cost is unknown.
    total_cost_usd: Decimal | None
    cost_per_fully_correct_extraction_usd: Decimal | None
    mean_seconds: Decimal | None  # waiting for the model, every attempt of a scored extraction


@dataclass
class ContractEvaluationRun:
    loaded_cases: LoadedCases
    model_name: str  # claude or qwen
    client: StructuredAnswerClient
    costs: ModelCosts
    repetitions: int
    maximum_cost_usd: Decimal
    runs_folder: Path
    provenance_run: ProvenanceRun  # its run ID is the evaluation run's
    # Decides what differently worded names and units mean. None: only the reviewer does.
    judge: WordingJudge | None = None
    judge_identity: dict[str, Any] = field(default_factory=dict)  # its server and settings

    def __post_init__(self) -> None:
        self.prompt_bytes_by_case = {case.case_id: prompt_bytes(case) for case in self.cases}
        self._recorded_client = RecordedModelClient(
            self.client,
            self.provenance_run,
            provider="anthropic" if self.model_name == "claude" else "ollama",
            source_system=EVALUATION_SOURCE_SYSTEM,
        )
        self._judge_calls: RecordedModelClient | None = None
        if self.judge is not None:
            self.judge, self._judge_calls = with_recorded_calls(self.judge, self.provenance_run)
        self._judge_decisions: dict[str, SavedJudgeDecisions] = {}
        self._result_event_ids: list[str] = []  # the last step behind each result
        self._reviewed_wordings_mistaken: dict[str, list[MistakenWording]] = {}

    @property
    def run_id(self) -> str:
        return self.provenance_run.run_id

    @property
    def folder(self) -> Path:
        return self.runs_folder / self.run_id

    @property
    def cases(self) -> tuple[ContractEvaluationCase, ...]:
        return self.loaded_cases.cases

    def estimated_cost_usd(self) -> Decimal:
        """A cautious estimate: every extraction uses all its attempts, and each answer, with
        the model's thinking, is twice as long as the reviewed one."""
        one_of_each = (
            self.costs.cost_with_every_attempt(
                self.prompt_bytes_by_case[case.case_id] // BYTES_PER_TOKEN,
                2 * (case.folder / REVIEWED_ANSWER_FILE).stat().st_size // BYTES_PER_TOKEN,
            )
            for case in self.cases
        )
        return self.repetitions * sum(one_of_each, Decimal(0))

    def most_one_can_cost(self, case: ContractEvaluationCase) -> Decimal:
        """The most one extraction could cost: a token for every byte of the prompt, and every
        answer as long as the limit allows."""
        return self.costs.cost_with_every_attempt(
            self.prompt_bytes_by_case[case.case_id] + TOKENS_ADDED_BY_THE_API,
            MAXIMUM_EXTRACTION_TOKENS,
        )

    def check_cost_limit(self) -> None:
        estimate = self.estimated_cost_usd()
        if estimate > self.maximum_cost_usd:
            raise ValueError(
                f"The run's estimated cost is ${estimate:.4f}, more than the limit of "
                f"${self.maximum_cost_usd} (maximum_cost_usd in config.toml). Run fewer cases or "
                "repetitions, or raise the limit."
            )

    def evaluate(self, model_identity: dict[str, Any]) -> RunSummary:
        """Run every case, save the results, and return the summary.

        model_identity says exactly which model and settings are used. An unexpected error is
        raised, after saving the results so far as a partial run.
        """
        if not self.cases:
            raise ValueError("There are no reviewed cases to evaluate.")
        self.check_cost_limit()
        self._check_the_judge()
        self.folder.mkdir(parents=True)
        for name in (RESPONSES_FILE, RESULTS_FILE):
            (self.folder / name).touch()
        started_at = datetime.now(UTC)
        logger.info(
            "Started contract evaluation run %s: %d case(s), %d repetition(s) each, with %s. "
            "Results go to %s.",
            self.run_id,
            len(self.cases),
            self.repetitions,
            self.client.model,
            self.folder,
        )
        results: list[ExtractionResult] = []
        stopped_because: str | None = "an unexpected error or an interruption; see the log"
        try:
            stopped_because = self._run_every_case(results)
        finally:
            summary = summarize(
                results,
                self.cases,
                self.repetitions,
                stopped_because,
                self._judge_summary(results),
            )
            self._write_run_file(summary, model_identity, started_at, len(results))
        return summary

    def _check_the_judge(self) -> None:
        """Read each case's saved judge decisions, and check that the judge tells the reviewed
        wordings apart. It runs before the first extraction, so a judge that cannot be reached
        stops the run before the model measured is called."""
        if self.judge is None:
            return
        for case in self.cases:
            self._judge_calls.what_it_is_asked = asked_about(case, "judge wordings")
            decisions = SavedJudgeDecisions.for_case(case, self.judge)
            self._judge_decisions[case.case_id] = decisions
            self._reviewed_wordings_mistaken[case.case_id] = decisions.reviewed_wordings_mistaken()
        self._judge_calls.take_event_ids()  # these answers are no extraction's score

    def _judge_summary(self, results: Sequence[ExtractionResult]) -> JudgeSummary | None:
        if self.judge is None:
            return None
        answers_differed = set()
        for result in results:
            decided_by_reviewer = {
                (meaning.field, normalized_wording(meaning.model_wording))
                for meaning in result.wording_meanings
                if meaning.decided_by is DecidedBy.REVIEWER
            }
            answers_differed |= {
                f"{result.case_id} {meaning.field}: {meaning.model_wording!r}"
                for meaning in result.wording_meanings
                if meaning.judge_answers_differed
                and (meaning.field, normalized_wording(meaning.model_wording))
                not in decided_by_reviewer
            }
        agreed: Counter[str] = Counter()
        decided: Counter[str] = Counter()
        for decisions in self._judge_decisions.values():
            for writer, agreement in decisions.agreement_with_reviewer().items():
                agreed[writer] += agreement.agreed
                decided[writer] += agreement.decided
        return JudgeSummary(
            model=self.judge.model,
            model_digest=self.judge.model_digest,
            is_the_model_measured=self.judge.model == self.client.model,
            new_decisions=sum(each.new_decisions for each in self._judge_decisions.values()),
            wordings_its_answers_differed_on=tuple(sorted(answers_differed)),
            reviewed_wordings_mistaken=tuple(
                f"{case_id} {each.field}: {each.wording!r} taken for {each.taken_for!r}"
                for case_id, mistaken in self._reviewed_wordings_mistaken.items()
                for each in mistaken
            ),
            agreement_with_reviewer={
                writer: JudgeAgreement(agreed[writer], decided[writer])
                for writer in sorted(decided)
            },
        )

    def _run_every_case(self, results: list[ExtractionResult]) -> str | None:
        """Add each extraction's result to results. Returns why the run stopped early, or
        None."""
        failed_in_a_row = 0
        spent = Decimal(0)
        for repetition in range(1, self.repetitions + 1):
            for case in self.cases:
                most_it_can_cost = self.most_one_can_cost(case)
                if spent + most_it_can_cost > self.maximum_cost_usd:
                    return (
                        f"the next extraction could pass the cost limit of "
                        f"${self.maximum_cost_usd} (${spent:.4f} spent)"
                    )
                result = self._extract_and_score(case, repetition)
                results.append(result)
                self._append(RESULTS_FILE, result)
                cost = _total_cost([result])
                spent += most_it_can_cost if cost is None else cost
                if result.outcome is ExtractionOutcome.JUDGE_FAILED:
                    return (
                        f"the judge failed, so {case.case_id}, repetition {repetition}, is not "
                        f"scored: {result.error}"
                    )
                if result.outcome is ExtractionOutcome.CALL_FAILED:
                    failed_in_a_row += 1
                    if failed_in_a_row == FAILED_CALLS_IN_A_ROW_THAT_STOP_A_RUN:
                        return f"{failed_in_a_row} calls in a row failed; the last: {result.error}"
                else:
                    failed_in_a_row = 0
        return None

    def _extract_and_score(
        self, case: ContractEvaluationCase, repetition: int
    ) -> ExtractionResult:
        attempts: list[AttemptResult] = []
        this_extraction = {"Repetition": repetition}
        self._recorded_client.what_it_is_asked = (
            asked_about(case, "extract contract") | this_extraction
        )
        started = time.monotonic()

        def keep(attempt: AnswerAttempt) -> None:
            self._append(
                RESPONSES_FILE,
                {
                    "run_id": self.run_id,
                    "case_id": case.case_id,
                    "repetition": repetition,
                    "attempt": attempt.number,
                    "received_at_utc": datetime.now(UTC),
                    "reply": attempt.reply.raw_reply,
                },
            )
            attempts.append(
                AttemptResult(
                    number=attempt.number,
                    model=attempt.reply.model,
                    tokens=attempt.reply.tokens,
                    cost_usd=self.costs.cost_of(attempt.reply.tokens),
                    seconds=round(attempt.seconds, 3),
                    problems=attempt.problems,
                )
            )

        extraction: ContractExtraction | None = None
        error: Exception | None = None
        try:
            extraction = extract_contract(
                case.packet_paths, answer_client=self._recorded_client, on_attempt=keep
            ).extraction
            outcome = ExtractionOutcome.ACCEPTED
        except AnswerRefusedError as err:
            outcome, error = ExtractionOutcome.REFUSED, err
        except AnswerCutOffError as err:
            outcome, error = ExtractionOutcome.CUT_OFF, err
        except AnswerDeclinedError as err:
            outcome, error = ExtractionOutcome.DECLINED, err
        except PromptTooLongError as err:
            outcome, error = ExtractionOutcome.DID_NOT_FIT, err
        except CALL_ERRORS as err:
            outcome, error = ExtractionOutcome.CALL_FAILED, err
        if error is not None:
            logger.warning(
                "%s, repetition %d: %s.", case.case_id, repetition, outcome, exc_info=error
            )
        error_text = None if error is None else f"{type(error).__name__}: {error}"
        extraction_event = self.provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source="; ".join(str(path) for path in case.packet_paths),
            destination=str(self.folder / RESULTS_FILE),
            status="success" if error is None else "failure",
            error_message=error_text,
            request_parameters=asked_about(case, "extract contract")
            | this_extraction
            | {"Outcome": outcome.value, "Attempts": len(attempts)},
            duration_seconds=time.monotonic() - started,
            inputs=self._recorded_client.take_event_ids(),
        )

        score: CaseScore | None = None
        exact_wording: CaseScore | None = None
        meanings: tuple[WordingMeaning, ...] = ()
        if extraction is not None:
            try:
                if self._judge_calls is not None:
                    self._judge_calls.what_it_is_asked = (
                        asked_about(case, "judge wordings") | this_extraction
                    )
                meanings = wording_meanings(
                    case,
                    extraction,
                    self._judge_decisions.get(case.case_id),
                    written_by=self.client.model,
                )
            except JUDGE_ERRORS as err:
                # The model's answer is kept with its tokens and cost, and the run stops: an
                # answer scored without the judge would not compare with the others.
                outcome = ExtractionOutcome.JUDGE_FAILED
                error_text = f"{type(err).__name__}: {err}"
                logger.exception(
                    "%s, repetition %d: the judge failed, so this extraction is not scored.",
                    case.case_id,
                    repetition,
                )
            else:
                score = score_extraction(case.reviewed_answer, extraction, meanings)
                exact_wording = score_extraction(case.reviewed_answer, extraction)
        elif outcome in NO_ACCEPTED_ANSWER:
            score = exact_wording = score_refusal(case.reviewed_answer)
        judge_event_ids = self._judge_calls.take_event_ids() if self._judge_calls else ()
        score_event_id = None
        if score is not None and exact_wording is not None:
            score_event_id = self.provenance_run.record_event(
                event_type="calculation",
                provider="sunstone",
                source="sunstone.contract_evaluation.scoring",
                destination=str(self.folder / RESULTS_FILE),
                status="success",
                request_parameters=asked_about(case, "score extraction")
                | this_extraction
                | scored_against(case, self._judge_decisions.get(case.case_id))
                | {"CorrectFields": score.correct, "Fields": len(score.field_scores)},
                inputs=(extraction_event.event_id, *judge_event_ids),
            ).event_id
            logger.info(
                "%s, repetition %d of %d: %s, %d of %d fields correct by meaning (%d wrong, %d "
                "missing, %d extra) and %d of %d by exact wording.",
                case.case_id,
                repetition,
                self.repetitions,
                outcome,
                score.correct,
                len(score.field_scores),
                score.wrong,
                score.missing,
                score.extra,
                exact_wording.correct,
                len(exact_wording.field_scores),
            )
        self._result_event_ids.append(score_event_id or extraction_event.event_id)
        return ExtractionResult(
            run_id=self.run_id,
            case_id=case.case_id,
            repetition=repetition,
            outcome=outcome,
            error=error_text,
            attempts=tuple(attempts),
            score=score,
            by_exact_wording=(
                None
                if exact_wording is None
                else ExactWordingScore(exact_wording.correct, len(exact_wording.field_scores))
            ),
            wording_meanings=meanings,
            extraction=extraction,
            score_event_id=score_event_id,
        )

    def _judge_in_run_file(self) -> dict[str, Any] | None:
        """What identifies the judge and the decisions it used."""
        if self.judge is None:
            return None
        return self.judge_identity | {
            "model": self.judge.model,
            "model_digest": self.judge.model_digest,
            "instructions_sha256": self.judge.instructions_sha256,
            "decisions_files": {
                case_id: {"path": str(decisions.path), "sha256": decisions.sha256()}
                for case_id, decisions in self._judge_decisions.items()
            },
        }

    def _append(self, file_name: str, record: Any) -> None:
        """Add one line of JSON to a file in the run's folder."""
        with (self.folder / file_name).open("ab") as file:
            file.write(_as_json(record) + b"\n")

    def _write_run_file(
        self,
        summary: RunSummary,
        model_identity: dict[str, Any],
        started_at: datetime,
        result_count: int,
    ) -> None:
        files = {}
        for name in (RESPONSES_FILE, RESULTS_FILE):
            content = (self.folder / name).read_bytes()
            files[name] = {
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        run_json = _as_json(
            {
                "run_id": self.run_id,
                "started_at_utc": started_at,
                "finished_at_utc": datetime.now(UTC),
                "model_name": self.model_name,
                "model": model_identity,
                "maximum_attempts": MAXIMUM_ATTEMPTS,
                "maximum_answer_tokens": MAXIMUM_EXTRACTION_TOKENS,
                "system_prompt_sha256": _sha256_of_text(SYSTEM_PROMPT),
                "system_prompt": SYSTEM_PROMPT,
                "schema_sha256": _sha256_of_text(schema_json()),
                "schema": schema_sent_to_the_model(ContractExtraction),
                "ontology_version": ONTOLOGY_VERSION,
                **_git_state(),
                "cost_evidence_class": "CALCULATED",
                "prices": [asdict(price) for price in self.costs.prices],
                "cases": [
                    {
                        "case_id": case.case_id,
                        "title": case.title,
                        "reviewed_by": case.reviewed_by,
                        "reviewed_on": case.reviewed_on,
                        "contract_sha256": case.contract_sha256,
                        "file_sha256": case.file_sha256,
                    }
                    for case in self.cases
                ],
                "skipped_cases": [asdict(skipped) for skipped in self.loaded_cases.skipped],
                "judge": self._judge_in_run_file(),
                "files": files,
                "summary": summary,
            },
            indent=2,
        )
        (self.folder / RUN_FILE).write_bytes(run_json + b"\n")
        # The load of this file names this event as its input (provenance.record_file_load).
        record_file_generation(
            self.provenance_run,
            generator="sunstone contract evaluate",
            file_path=self.folder / RESULTS_FILE,
            row_count=result_count,
            generation_parameters={
                "SourceSystem": EVALUATION_SOURCE_SYSTEM,
                "Status": summary.status,
            },
            duration_seconds=(datetime.now(UTC) - started_at).total_seconds(),
            inputs=self._result_event_ids,
        )
        logger.info(
            "Saved contract evaluation run %s (%s) to %s: %s (%s), %s (%s) and %s (%s).",
            self.run_id,
            summary.status,
            self.folder,
            RESPONSES_FILE,
            human_size(files[RESPONSES_FILE]["size_bytes"]),
            RESULTS_FILE,
            human_size(files[RESULTS_FILE]["size_bytes"]),
            RUN_FILE,
            human_size(len(run_json)),
        )


def summarize(
    results: Sequence[ExtractionResult],
    cases: Sequence[ContractEvaluationCase],
    repetitions: int,
    stopped_because: str | None,
    judge: JudgeSummary | None = None,
) -> RunSummary:
    """The run's totals. Refused extractions count in the accuracy, and every answered call
    counts in the cost."""
    scored = [result for result in results if result.score is not None]
    field_scores = [score for result in scored for score in result.score.field_scores]
    counts = Counter(score.result for score in field_scores)
    decided_by = Counter(score.decided_by for score in field_scores)
    correct_by_exact_wording = sum(result.by_exact_wording.correct for result in scored)
    fields_by_exact_wording = sum(result.by_exact_wording.fields for result in scored)
    outcomes = Counter(result.outcome for result in results)
    fully_correct = [result for result in scored if result.score.fully_correct]
    total_cost = _total_cost(results)
    scored_tokens = _total_tokens(scored)
    input_kinds = (scored_tokens.input, scored_tokens.cache_write, scored_tokens.cache_read)
    input_tokens = [count for count in input_kinds if count is not None]
    seconds = [Decimal(str(attempt.seconds)) for r in scored for attempt in r.attempts]

    def accuracy(scores: Sequence[FieldScore]) -> Decimal | None:
        return _share(sum(score.result is FieldResult.CORRECT for score in scores), len(scores))

    accuracy_by_field_type = {}
    for field_type in FieldType:
        type_accuracy = accuracy([s for s in field_scores if s.field_type is field_type])
        if type_accuracy is not None:
            accuracy_by_field_type[field_type.value] = type_accuracy

    return RunSummary(
        status="complete" if stopped_because is None else "partial",
        stopped_because=stopped_because,
        cases=len(cases),
        repetitions=repetitions,
        too_few_cases_to_compare_models=len(cases) < CASES_FOR_A_COMPARISON,
        extractions_scored=len(scored),
        calls_failed=outcomes[ExtractionOutcome.CALL_FAILED],
        packets_that_did_not_fit=outcomes[ExtractionOutcome.DID_NOT_FIT],
        field_accuracy=accuracy(field_scores),
        accuracy_by_field_type=accuracy_by_field_type,
        fields=len(field_scores),
        correct_fields=counts[FieldResult.CORRECT],
        wrong_fields=counts[FieldResult.WRONG],
        missing_fields=counts[FieldResult.MISSING],
        extra_fields=counts[FieldResult.EXTRA],
        field_accuracy_by_exact_wording=_share(correct_by_exact_wording, fields_by_exact_wording),
        correct_fields_by_exact_wording=correct_by_exact_wording,
        fields_by_exact_wording=fields_by_exact_wording,
        fields_decided_by_judge=decided_by[DecidedBy.JUDGE],
        fields_the_judge_decided_are_the_same=sum(
            score.decided_by is DecidedBy.JUDGE and score.result is FieldResult.CORRECT
            for score in field_scores
        ),
        fields_decided_by_reviewer=decided_by[DecidedBy.REVIEWER],
        judge=judge,
        fully_correct=len(fully_correct),
        share_fully_correct=_share(len(fully_correct), len(scored)),
        repetitions_fully_correct_by_case={
            case.case_id: sum(result.case_id == case.case_id for result in fully_correct)
            for case in cases
        },
        refusal_rate=_share(outcomes[ExtractionOutcome.REFUSED], len(scored)),
        cut_off_or_declined=(
            outcomes[ExtractionOutcome.CUT_OFF] + outcomes[ExtractionOutcome.DECLINED]
        ),
        mean_attempts=_share(sum(len(result.attempts) for result in scored), len(scored)),
        total_tokens=_total_tokens(results),
        mean_input_tokens=_share(sum(input_tokens), len(scored)) if input_tokens else None,
        mean_output_tokens=(
            None if scored_tokens.output is None else _share(scored_tokens.output, len(scored))
        ),
        total_cost_usd=total_cost,
        cost_per_fully_correct_extraction_usd=(
            None if total_cost is None else _share(total_cost, len(fully_correct))
        ),
        mean_seconds=_share(sum(seconds, Decimal(0)), len(scored)),
    )


def with_recorded_calls(
    judge: WordingJudge, provenance_run: ProvenanceRun
) -> tuple[WordingJudge, RecordedModelClient]:
    """The same judge with its calls recorded in the provenance log, and what records them."""
    recorded = RecordedModelClient(
        judge.client, provenance_run, provider="ollama", source_system=EVALUATION_SOURCE_SYSTEM
    )
    return WordingJudge(recorded, model_digest=judge.model_digest), recorded


def asked_about(case: ContractEvaluationCase, purpose: str) -> dict[str, Any]:
    """What every provenance event about a case says: the step's purpose, and which contract."""
    return {
        "SourceSystem": EVALUATION_SOURCE_SYSTEM,
        "Purpose": purpose,
        "CaseId": case.case_id,
        "ContractSha256": case.contract_sha256,
    }


def scored_against(
    case: ContractEvaluationCase, decisions: SavedJudgeDecisions | None
) -> dict[str, str | None]:
    """The files a score was calculated from, besides the extraction."""
    return {
        "ReviewedAnswerSha256": case.file_sha256[REVIEWED_ANSWER_FILE],
        "CaseDescriptionSha256": case.file_sha256[DESCRIPTION_FILE],
        "JudgeDecisionsSha256": None if decisions is None else decisions.sha256(),
    }


def prompt_bytes(case: ContractEvaluationCase) -> int:
    """The size of the first prompt: the instructions, the schema and the packet."""
    message = contract_packet_message(read_contract_packet(case.packet_paths))
    return sum(len(text.encode("utf-8")) for text in (SYSTEM_PROMPT, schema_json(), message))


def schema_json() -> str:
    """The schema as the text whose size and SHA-256 a run records."""
    return json.dumps(schema_sent_to_the_model(ContractExtraction))


def _share(part: int | Decimal, whole: int) -> Decimal | None:
    return Decimal(part) / Decimal(whole) if whole else None


def _total_tokens(results: Sequence[ExtractionResult]) -> TokenCounts:
    """The tokens of every attempt. A kind no call reported stays None."""
    calls = [attempt.tokens for result in results for attempt in result.attempts]

    def total(kind: str) -> int | None:
        reported = [count for tokens in calls if (count := getattr(tokens, kind)) is not None]
        return sum(reported) if reported else None

    return TokenCounts(
        input=total("input"),
        cache_write=total("cache_write"),
        cache_read=total("cache_read"),
        output=total("output"),
    )


def _total_cost(results: Sequence[ExtractionResult]) -> Decimal | None:
    costs = [attempt.cost_usd for result in results for attempt in result.attempts]
    return None if None in costs else sum(costs, Decimal(0))


def _as_json(record: Any, indent: int | None = None) -> bytes:
    """JSON with amounts as text, so none passes through floating point."""
    return TypeAdapter(Any).dump_json(record, indent=indent)


def _sha256_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _git_state() -> dict[str, Any]:
    """The commit of the code that ran, and whether files had changed since."""

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    return {
        "git_commit": git("rev-parse", "HEAD"),
        "git_has_uncommitted_changes": bool(git("status", "--porcelain")),
    }
