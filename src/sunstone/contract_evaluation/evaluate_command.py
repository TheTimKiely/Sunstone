"""What `sunstone contract evaluate`, `eval-load` and `eval-report` do.

evaluate chooses the cases, the model and the judge, runs, shows the results in a table and loads
them into PostgreSQL. eval-load loads runs made earlier, and scores every stored answer again with
today's rulings. eval-report shows what is stored.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic

from sunstone.config import LOCAL_DATA_DIR, ContractEvaluationSettings
from sunstone.contract_evaluation.accuracy_report import accuracy_report, read_evaluated_runs
from sunstone.contract_evaluation.cases import LoadedCases, load_evaluation_cases
from sunstone.contract_evaluation.costs import ModelCosts
from sunstone.contract_evaluation.evaluation_run import (
    ContractEvaluationRun,
    JudgeSummary,
    RunSummary,
)
from sunstone.contract_evaluation.stored_runs import (
    LoadOutcome,
    check_evaluation_tables_exist,
    load_evaluation_runs,
)
from sunstone.contract_evaluation.wording_judge import WordingJudge
from sunstone.db import connection
from sunstone.ollama_client import OllamaAnswerClient
from sunstone.provenance import ProvenanceRun, load_provenance_events
from sunstone.structured_answers import MAXIMUM_ATTEMPTS, ClaudeAnswerClient

logger = logging.getLogger(__name__)

RUNS_FOLDER = LOCAL_DATA_DIR / "evals" / "contract_extraction"
NO_JUDGE = (
    "A name or unit counts only when it is worded as in the reviewed answer, or as you decided "
    "in case.toml."
)


def evaluate_contract_extraction(
    cases_folder: Path,
    *,
    model_name: str,  # claude or qwen
    settings: ContractEvaluationSettings,
    repetitions: int | None,
    case_ids: Sequence[str],
    dry_run: bool,
    show: Callable[[str], object],
    events_path: Path,
    use_judge: bool = True,
    load: bool = True,
) -> None:
    """load stores the results in PostgreSQL at the end. A run without the judge is never stored:
    every stored score is made with the judge, so that all of them compare."""
    load = load and use_judge
    cases = chosen_cases(load_evaluation_cases(cases_folder), case_ids)
    is_claude = model_name == "claude"
    model = settings.claude_model if is_claude else settings.qwen_model
    client: ClaudeAnswerClient | OllamaAnswerClient
    if is_claude:
        # The library needs credentials to make its client, so a dry run goes without one.
        claude_client = None if dry_run else anthropic.Anthropic()
        client = ClaudeAnswerClient(claude_client, model, settings.claude_effort)
    else:
        client = OllamaAnswerClient(
            settings.qwen_base_url,
            model,
            context_tokens=settings.qwen_context_tokens,
            thinking=settings.qwen_thinking,
        )
    judge_client = judge_model_client(settings) if use_judge else None
    run = ContractEvaluationRun(
        loaded_cases=cases,
        model_name=model_name,
        client=client,
        costs=ModelCosts(model, settings.prices if is_claude else None),
        repetitions=repetitions or settings.repetitions,
        maximum_cost_usd=settings.maximum_cost_usd,
        runs_folder=RUNS_FOLDER,
        provenance_run=ProvenanceRun.start(events_path),
        judge=None if judge_client is None else WordingJudge(judge_client),
    )
    show(planned_run(run, settings.judge_base_url))
    if dry_run:
        return
    run.check_cost_limit()
    if load:
        # Before any model is called, so a run is not paid for and then has nowhere to go.
        with connection() as conn:
            check_evaluation_tables_exist(conn)
    if judge_client is not None:
        # Before the model measured is called, so a judge that cannot be reached costs nothing.
        run.judge_identity = judge_client.prepare()
        run.judge.model_digest = run.judge_identity["digest"]
    identity = (
        claude_identity(client) if isinstance(client, ClaudeAnswerClient) else client.prepare()
    )
    summary = run.evaluate(identity)
    show(f"\nResults of run {run.run_id}, in {run.folder}\n\n{results_table(summary)}")
    load_command = f'sunstone contract eval-load "{cases_folder}" "{run.folder}"'
    if not load:
        show(f"\nNot stored in PostgreSQL. To store it, scored with the judge:\n  {load_command}")
        return
    try:
        outcome = _load(
            cases_folder,
            [run.folder],
            WordingJudge(judge_client, model_digest=run.judge.model_digest),
            run.provenance_run,
        )
    except Exception:
        show(
            f"\nThe run is saved in {run.folder} but was not stored in PostgreSQL. Once the error "
            f"below is solved, store it without calling the model again:\n  {load_command}"
        )
        raise
    show(f"\n{what_was_loaded(outcome)}")


def load_saved_runs(
    cases_folder: Path,
    run_folders: Sequence[Path],
    *,
    settings: ContractEvaluationSettings,
    outside_trend_because: str | None,
    events_path: Path,
    show: Callable[[str], object],
) -> None:
    """What `sunstone contract eval-load` does."""
    if outside_trend_because is not None and not run_folders:
        raise ValueError("--outside-trend needs the folder of each run it is about")
    judge_client = judge_model_client(settings)
    digest = judge_client.prepare()["digest"]
    outcome = _load(
        cases_folder,
        run_folders,
        WordingJudge(judge_client, model_digest=digest),
        ProvenanceRun.start(events_path),
        outside_trend_because,
    )
    show(what_was_loaded(outcome))


def stored_accuracy_report(run_id: str | None, *, markdown: bool) -> str:
    """What `sunstone contract eval-report` prints."""
    with connection() as conn:
        check_evaluation_tables_exist(conn)
        return accuracy_report(read_evaluated_runs(conn), run_id, markdown=markdown)


def _load(
    cases_folder: Path,
    run_folders: Sequence[Path],
    judge: WordingJudge,
    provenance_run: ProvenanceRun,
    outside_trend_because: str | None = None,
) -> LoadOutcome:
    # Every case in the folder, read now: a load scores all the stored answers, not one run's.
    cases = load_evaluation_cases(cases_folder)
    with connection() as conn:
        outcome = load_evaluation_runs(
            conn, run_folders, cases, judge, provenance_run, outside_trend_because
        )
        if provenance_run.events_path.is_file():
            load_provenance_events(conn, provenance_run.events_path)
    return outcome


def what_was_loaded(outcome: LoadOutcome) -> str:
    lines = [
        f"Stored run {run_id} in PostgreSQL (sunstone.eval_run and sunstone.fact_evaluation)."
        for run_id in outcome.loaded
    ]
    lines += [f"Run {run_id} was already stored." for run_id in outcome.already_stored]
    lines.append(
        f"Scored {outcome.answers_scored} stored answer(s) again with today's reviewed answers "
        f"and rulings; {outcome.scores_changed} changed."
    )
    lines.append("See `sunstone contract eval-report`.")
    return "\n".join(lines)


def judge_model_client(settings: ContractEvaluationSettings) -> OllamaAnswerClient:
    """The judge's model. No separate thinking: the judge gives its reason as part of its answer.
    Temperature 0 keeps chance out of its answers as far as the server allows."""
    return OllamaAnswerClient(
        settings.judge_base_url,
        settings.judge_model,
        context_tokens=settings.judge_context_tokens,
        thinking=False,
        temperature=0,
    )


def chosen_cases(loaded: LoadedCases, case_ids: Sequence[str]) -> LoadedCases:
    """Only the cases asked for, or all of them when none is named."""
    if not case_ids:
        return loaded
    unknown = sorted(set(case_ids) - {case.case_id for case in loaded.cases})
    if unknown:
        reasons = [f"{skipped.folder_name}: {skipped.reason}" for skipped in loaded.skipped]
        raise ValueError(
            f"There is no reviewed case {', '.join(unknown)}."
            + (f" Skipped: {'; '.join(reasons)}" if reasons else "")
        )
    return dataclasses.replace(
        loaded, cases=tuple(case for case in loaded.cases if case.case_id in case_ids)
    )


def claude_identity(client: ClaudeAnswerClient) -> dict[str, Any]:
    """What identifies the Claude model and settings. Asking the API for the model is free, and
    fails here, before the run, when the key or the model's name is wrong."""
    model = client.claude_client.models.retrieve(client.model)
    logger.info("The Claude API confirmed the model %s (%s).", model.id, model.display_name)
    return {
        "model": model.id,
        "effort": client.effort,
        "api": "Claude API",
        "anthropic_sdk_version": anthropic.__version__,
    }


def planned_run(run: ContractEvaluationRun, judge_server: str) -> str:
    lines = [f"Model: {run.client.model}"]
    if run.judge is None:
        lines.append(f"Judge: none. {NO_JUDGE}")
    else:
        lines.append(
            f"Judge: {run.judge.model} at {judge_server}, for names and units worded unlike the "
            "reviewed answer; no API cost"
        )
    lines.append(f"Cases: {len(run.cases)} reviewed")
    lines += [f"  {case.case_id}  {case.title}" for case in run.cases]
    lines += [f"  Skipped {s.folder_name}: {s.reason}" for s in run.loaded_cases.skipped]
    extractions = len(run.cases) * run.repetitions
    lines.append(
        f"{run.repetitions} repetition(s) of each: {extractions} to "
        f"{extractions * MAXIMUM_ATTEMPTS} calls"
    )
    if run.costs.is_free:
        lines.append("API cost: none, the model is on your network")
    else:
        estimate = run.estimated_cost_usd()
        lines.append(
            f"Estimated cost: up to ${estimate:.4f}, if every extraction needs all "
            f"{MAXIMUM_ATTEMPTS} attempts (limit ${run.maximum_cost_usd})"
        )
        if estimate > run.maximum_cost_usd:
            lines.append("The run would be refused: the estimate is over the limit.")
    return "\n".join(lines)


def results_table(summary: RunSummary) -> str:
    tokens = summary.total_tokens
    judge = summary.judge
    different = summary.fields_decided_by_judge - summary.fields_the_judge_decided_are_the_same
    rows = [
        ("Status", summary.status),
        ("Extractions scored", str(summary.extractions_scored)),
        (
            "Fields correct, by meaning",
            _share_of(summary.field_accuracy, summary.correct_fields, summary.fields),
        ),
        *(
            (f"  {name.replace('_', ' ')}", _percent(accuracy))
            for name, accuracy in summary.accuracy_by_field_type.items()
        ),
        (
            "Fields correct, by exact wording",
            _share_of(
                summary.field_accuracy_by_exact_wording,
                summary.correct_fields_by_exact_wording,
                summary.fields_by_exact_wording,
            ),
        ),
        (
            "Fields wrong / missing / extra",
            f"{summary.wrong_fields} / {summary.missing_fields} / {summary.extra_fields}",
        ),
        *(
            [
                (
                    "Names and units the judge decided",
                    f"{summary.fields_decided_by_judge} "
                    f"({summary.fields_the_judge_decided_are_the_same} the same, "
                    f"{different} different)",
                )
            ]
            if judge
            else []
        ),
        ("Names and units you decided", str(summary.fields_decided_by_reviewer)),
        ("Extractions fully correct", f"{summary.fully_correct} of {summary.extractions_scored}"),
        *(
            (f"  {case_id}", f"{count} of {summary.repetitions}")
            for case_id, count in summary.repetitions_fully_correct_by_case.items()
        ),
        ("Refused after the last attempt", _percent(summary.refusal_rate)),
        ("Cut off or declined", str(summary.cut_off_or_declined)),
        ("Calls failed (not scored)", str(summary.calls_failed)),
        ("Packets too long (not scored)", str(summary.packets_that_did_not_fit)),
        ("Mean attempts", _number(summary.mean_attempts, 2)),
        ("Mean seconds per extraction", _number(summary.mean_seconds, 1)),
        ("Input tokens: new", _number(tokens.input)),
        ("  written to the cache", _number(tokens.cache_write)),
        ("  read from the cache", _number(tokens.cache_read)),
        ("Output tokens", _number(tokens.output)),
        ("API cost (calculated)", _usd(summary.total_cost_usd)),
        (
            "Cost per fully correct extraction",
            _usd(summary.cost_per_fully_correct_extraction_usd),
        ),
        ("Judge", "none" if judge is None else _judge_name(judge)),
        *([("  wordings it decided in this run", str(judge.new_decisions))] if judge else []),
    ]
    width = max(len(label) for label, _ in rows)
    lines = [f"{label:<{width}}  {value}" for label, value in rows]
    lines += [f"\n{note}" for note in _notes_on_the_judge(judge)]
    if summary.stopped_because:
        lines.append(f"\nThe run stopped early: {summary.stopped_because}.")
    if summary.too_few_cases_to_compare_models:
        lines.append(
            f"\n{summary.cases} case(s) are too few to say that one model is better than another."
        )
    return "\n".join(lines)


def _judge_name(judge: JudgeSummary) -> str:
    build = "" if judge.model_digest is None else f" (build {judge.model_digest[:12]})"
    return f"{judge.model}{build}"


def _notes_on_the_judge(judge: JudgeSummary | None) -> list[str]:
    """What a reader needs to know before trusting the fields correct by meaning."""
    if judge is None:
        return [f"No judge was used. {NO_JUDGE}"]
    notes = []
    if judge.is_the_model_measured:
        notes.append(
            "The judge is also the model measured here, and a model can favour its own wording."
        )
    if judge.agreement_with_reviewer:
        notes += [
            f"The judge agreed with your decision on {agreement.agreed} of {agreement.decided} "
            f"names and units written by {writer}."
            for writer, agreement in judge.agreement_with_reviewer.items()
        ]
    else:
        notes.append(
            "You have decided none of the wordings the judge decided, so how often the judge is "
            "right is not measured yet. Its decisions and reasons are in judge_decisions.json in "
            "each case's folder; accept or reject a wording in case.toml to overrule one."
        )
    if judge.wordings_its_answers_differed_on:
        notes.append(
            "The judge's two answers differed on these, so each counts as different until you "
            "decide:\n  " + "\n  ".join(judge.wordings_its_answers_differed_on)
        )
    if judge.reviewed_wordings_mistaken:
        notes.append(
            "The judge took one reviewed wording for another, so it may be too lenient with "
            "these:\n  " + "\n  ".join(judge.reviewed_wordings_mistaken)
        )
    return notes


def _share_of(share: Decimal | None, part: int, whole: int) -> str:
    return "not available" if share is None else f"{share:.1%} ({part:,} of {whole:,})"


def _percent(share: Decimal | None) -> str:
    return "not available" if share is None else f"{share:.1%}"


def _number(value: int | Decimal | None, places: int = 0) -> str:
    return "not reported" if value is None else f"{value:,.{places}f}"


def _usd(amount: Decimal | None) -> str:
    return "not available" if amount is None else f"${amount:.6f}"
