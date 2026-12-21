"""Load evaluation runs into PostgreSQL, and keep every stored score up to date.

A run's folder (evaluation_run.py) becomes one sunstone.eval_run row and one
sunstone.fact_evaluation row per contract per repetition (sql/017_contract_evaluation.sql).

Every load then scores all the stored answers again, with today's reviewed answers, rulings and
judge decisions, so that runs made before and after a ruling can be compared. No model being
measured is called: only the judge, for a wording it has not decided yet. The first score stays
beside the new one (correct_fields_when_run). An answer whose contract file has changed cannot be
scored against today's answer; it keeps its last score and says why (not_comparable_because).

How a load is kept honest:

- The results file must have the checksum run.json gives, and the rows written must add up to
  run.json's own totals. Otherwise nothing is loaded.
- Everything one command loads and scores is one transaction.
- A run already stored is not stored again, so loading twice changes nothing.

How a figure is traced: fact_evaluation.score_event_id_when_run names the provenance event of the
first score; its inputs lead to the extraction, the model calls and the contract's SHA-256.
score_event_id names the event of the current score. ingestion_batch_id names the load.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError

from sunstone.contract_evaluation.cases import (
    DESCRIPTION_FILE,
    JUDGE_DECISIONS_FILE,
    REVIEWED_ANSWER_FILE,
    ContractEvaluationCase,
    LoadedCases,
)
from sunstone.contract_evaluation.evaluation_run import (
    NO_ACCEPTED_ANSWER,
    RESULTS_FILE,
    RUN_FILE,
    asked_about,
    schema_json,
    scored_against,
    with_recorded_calls,
)
from sunstone.contract_evaluation.judge_decisions import SavedJudgeDecisions, wording_meanings
from sunstone.contract_evaluation.recorded_model_calls import RecordedModelClient
from sunstone.contract_evaluation.scoring import (
    CaseScore,
    FieldScore,
    WordingMeaning,
    score_extraction,
    score_refusal,
)
from sunstone.contract_evaluation.wording_judge import WordingJudge
from sunstone.contract_extraction import SYSTEM_PROMPT
from sunstone.contract_ontology import ContractExtraction
from sunstone.logging_setup import human_size
from sunstone.provenance import EVALUATION_SOURCE_SYSTEM, ProvenanceRun, record_file_load

logger = logging.getLogger(__name__)

MIGRATION = "017_contract_evaluation.sql"
# Raise this when the way a run's files become rows changes.
TRANSFORMATION_VERSION = "contract-evaluation-v1"
METRIC_NAME = "contract_field_accuracy"  # in metric_core/metric_catalog.toml
DESTINATION_TABLE = "sunstone.fact_evaluation"

USE_CASE_ID = "UC-SUNSTONE-CONTRACT-EXTRACTION"
USE_CASE_NAME = "Sunstone contract extraction"
USE_CASE_DESCRIPTION = (
    "Sunstone's own use of AI: reading vendor contracts into facts. It belongs to no division of "
    "the company, and has evaluation runs only: no spend or value."
)


@dataclass(frozen=True)
class Workload:
    workload_id: str
    name: str
    provider: str


# By run.json's model_name.
WORKLOADS = {
    "claude": Workload(
        "WL-CONTRACT-EXTRACTION-CLAUDE", "Contract extraction, Claude", "Anthropic"
    ),
    "qwen": Workload("WL-CONTRACT-EXTRACTION-QWEN", "Contract extraction, Qwen", "Ollama"),
}


class UnusableRunError(ValueError):
    """A run's folder that cannot be loaded, with the reason. Nothing was loaded."""


@dataclass(frozen=True)
class LoadOutcome:
    """What one load did."""

    loaded: tuple[str, ...]  # run IDs stored for the first time
    already_stored: tuple[str, ...]
    rows_loaded: int
    answers_scored: int  # stored answers scored again, over every stored run
    scores_changed: int


@dataclass(frozen=True)
class SavedRun:
    """A run's folder, read and checked."""

    folder: Path
    run: dict[str, Any]  # run.json
    results: tuple[dict[str, Any], ...]  # results.jsonl
    results_sha256: str
    results_bytes: int

    @property
    def run_id(self) -> str:
        return self.run["run_id"]


def check_evaluation_tables_exist(conn: Any) -> None:
    """Raise, saying what to do, when this database has no tables for evaluation runs. Called
    before a run, so that a run is not paid for and then found to have nowhere to go."""
    (table,) = conn.execute("SELECT to_regclass('sunstone.eval_run')").fetchone()
    if table is None:
        raise RuntimeError(
            f"This database has no tables for evaluation runs ({MIGRATION} is not applied). Run "
            "`sunstone db init` for this install. `sunstone contract evaluate --no-load` works "
            "without them."
        )


def load_evaluation_runs(
    conn: Any,
    run_folders: Sequence[Path],
    cases: LoadedCases,
    judge: WordingJudge,
    provenance_run: ProvenanceRun,
    outside_trend_because: str | None = None,
) -> LoadOutcome:
    """Store each run that is not stored yet, then score every stored answer again.

    cases are all the reviewed cases, not only those the runs used: a stored answer whose case is
    not among them is marked as not comparable. outside_trend_because, when given, is recorded on
    every run in run_folders, stored before or not.
    """
    check_evaluation_tables_exist(conn)
    started = time.monotonic()
    saved_runs = [read_saved_run(folder) for folder in run_folders]
    recorded_judge, judge_calls = with_recorded_calls(judge, provenance_run)
    loaded: list[SavedRun] = []
    already_stored: list[str] = []
    try:
        for saved in saved_runs:
            if _is_stored(conn, saved):
                already_stored.append(saved.run_id)
            else:
                _store(conn, saved, cases)
                _check_totals(conn, saved)
                loaded.append(saved)
        if outside_trend_because is not None:
            conn.execute(
                "UPDATE sunstone.eval_run SET outside_trend_because = %s "
                "WHERE eval_run_id = ANY(%s)",
                (outside_trend_because, [saved.run_id for saved in saved_runs]),
            )
        scored, changed = _score_stored_answers_again(
            conn, cases, recorded_judge, judge_calls, provenance_run
        )
        conn.commit()
    except Exception as error:
        conn.rollback()
        for saved in saved_runs:
            _record_load(provenance_run, saved, time.monotonic() - started, error)
        raise
    for saved in loaded:
        _record_load(provenance_run, saved, time.monotonic() - started)
        logger.info(
            "Loaded evaluation run %s from %s into sunstone.eval_run and %s (%d row(s), %s).",
            saved.run_id,
            saved.folder / RESULTS_FILE,
            DESTINATION_TABLE,
            len(saved.results),
            human_size(saved.results_bytes),
        )
    return LoadOutcome(
        loaded=tuple(saved.run_id for saved in loaded),
        already_stored=tuple(already_stored),
        rows_loaded=sum(len(saved.results) for saved in loaded),
        answers_scored=scored,
        scores_changed=changed,
    )


def read_saved_run(folder: Path) -> SavedRun:
    """Read a run's folder and check that its results are the ones run.json describes."""
    run_file = folder / RUN_FILE
    if not run_file.is_file():
        raise UnusableRunError(f"{folder} is not an evaluation run's folder: it has no {RUN_FILE}")
    run = json.loads(run_file.read_text(encoding="utf-8"))
    content = (folder / RESULTS_FILE).read_bytes()
    sha256 = hashlib.sha256(content).hexdigest()
    if sha256 != run["files"][RESULTS_FILE]["sha256"]:
        raise UnusableRunError(
            f"{folder / RESULTS_FILE} has changed since the run: its SHA-256 is not the one in "
            f"{RUN_FILE}"
        )
    if run["model_name"] not in WORKLOADS:
        raise UnusableRunError(f"{run_file}: there is no workload for {run['model_name']!r}")
    results = tuple(json.loads(line) for line in content.decode("utf-8").splitlines())
    logger.info(
        "Read evaluation run %s from %s (%d result(s), %s).",
        run["run_id"],
        folder,
        len(results),
        human_size(len(content)),
    )
    return SavedRun(folder, run, results, sha256, len(content))


def _is_stored(conn: Any, saved: SavedRun) -> bool:
    row = conn.execute(
        "SELECT b.source_sha256 FROM sunstone.eval_run AS r "
        "JOIN sunstone.ingestion_batch AS b USING (ingestion_batch_id) WHERE r.eval_run_id = %s",
        (saved.run_id,),
    ).fetchone()
    if row is None:
        return False
    if row[0] != saved.results_sha256:
        raise UnusableRunError(
            f"Run {saved.run_id} is already stored with other results than {saved.folder} has"
        )
    logger.info("Evaluation run %s is already stored; it is not stored again.", saved.run_id)
    return True


# --- storing a run ------------------------------------------------------------------------


def _store(conn: Any, saved: SavedRun, cases: LoadedCases) -> None:
    run = saved.run
    workload = WORKLOADS[run["model_name"]]
    conn.execute(
        "INSERT INTO sunstone.dim_use_case (use_case_id, name, description, lifecycle_stage) "
        "VALUES (%s, %s, %s, 'PILOT') ON CONFLICT (use_case_id) DO NOTHING",
        (USE_CASE_ID, USE_CASE_NAME, USE_CASE_DESCRIPTION),
    )
    conn.execute(
        "INSERT INTO sunstone.dim_ai_workload (workload_id, use_case_id, name, provider) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (workload_id) DO NOTHING",
        (workload.workload_id, USE_CASE_ID, workload.name, workload.provider),
    )
    batch_id = uuid4()
    _insert(
        conn,
        "ingestion_batch",
        {
            "ingestion_batch_id": batch_id,
            "domain": "evaluation",
            "source_filename": RESULTS_FILE,
            "source_sha256": saved.results_sha256,
            "record_count": len(saved.results),
            "transformation_version": TRANSFORMATION_VERSION,
            "source_system": EVALUATION_SOURCE_SYSTEM,
            "source_snapshot_key": saved.run_id,
        },
    )
    _insert(
        conn,
        "eval_run",
        {
            "eval_run_id": saved.run_id,
            "use_case_id": USE_CASE_ID,
            "workload_id": workload.workload_id,
            "started_at": run["started_at_utc"],
            "finished_at": run["finished_at_utc"],
            "status": run["summary"]["status"],
            "stopped_because": run["summary"]["stopped_because"],
            "model_id": run["model"]["model"],
            "model_settings": json.dumps(run["model"]),
            "judge_settings": json.dumps(run["judge"]) if run.get("judge") else None,
            "instructions_sha256": run["system_prompt_sha256"],
            "instructions": _text_if_unchanged(
                run.get("system_prompt"), SYSTEM_PROMPT, run["system_prompt_sha256"]
            ),
            "answer_schema_sha256": run["schema_sha256"],
            "answer_schema": _text_if_unchanged(
                json.dumps(run["schema"]) if "schema" in run else None,
                schema_json(),
                run["schema_sha256"],
            ),
            "ontology_version": run["ontology_version"],
            "git_commit": run["git_commit"],
            "git_has_uncommitted_changes": run["git_has_uncommitted_changes"],
            "repetitions": run["summary"]["repetitions"],
            "case_count": len(run["cases"]),
            "token_prices": json.dumps(run["prices"]),
            "summary_when_run": json.dumps(run["summary"]),
            "ingestion_batch_id": batch_id,
        },
    )
    sources = {case.case_id: case.source for case in cases.cases}
    contracts = {case["case_id"]: _contract_sha256(case) for case in run["cases"]}
    for result in saved.results:
        _insert(
            conn,
            "fact_evaluation",
            _row(saved, result, workload, batch_id, sources, contracts),
        )


def _row(
    saved: SavedRun,
    result: dict[str, Any],
    workload: Workload,
    batch_id: UUID,
    sources: dict[str, str],
    contracts: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """One result as a fact_evaluation row, with the score the run gave it."""
    case_id, repetition = result["case_id"], result["repetition"]
    record_id = f"{saved.run_id}/{case_id}/{repetition}"
    attempts = result["attempts"]
    costs = [attempt["cost_usd"] for attempt in attempts]
    fields = None if result["score"] is None else result["score"]["field_scores"]
    exact = result.get("by_exact_wording") or {}
    judge = saved.run.get("judge")
    row = {
        "evaluation_id": f"{EVALUATION_SOURCE_SYSTEM}/{record_id}",
        "use_case_id": USE_CASE_ID,
        "workload_id": workload.workload_id,
        "metric_name": METRIC_NAME,
        "evaluator_type": "comparison with a reviewed answer",
        "evaluator_name": _evaluator(judge["model"] if judge else None),
        "evaluated_at": saved.run["finished_at_utc"],
        "evidence_class": "OBSERVED",
        "source_system": EVALUATION_SOURCE_SYSTEM,
        "source_record_id": record_id,
        "eval_run_id": saved.run_id,
        "case_id": case_id,
        "repetition": repetition,
        "outcome": result["outcome"],
        "error_message": result["error"],
        "contract_source": sources.get(case_id),
        "contract_sha256": json.dumps(contracts[case_id]),
        "attempts": len(attempts),
        "model_seconds": sum((Decimal(str(each["seconds"])) for each in attempts), Decimal(0)),
        "calculated_cost_usd": None if None in costs else sum(map(Decimal, costs), Decimal(0)),
        "cost_evidence_class": "CALCULATED",
        "extraction": json.dumps(result["extraction"]) if result["extraction"] else None,
        "wording_meanings": json.dumps(result.get("wording_meanings", [])),
        "correct_fields_by_exact_wording": exact.get("correct"),
        "fields_by_exact_wording": exact.get("fields"),
        "score_event_id": result.get("score_event_id"),
        "score_event_id_when_run": result.get("score_event_id"),
        "ingestion_batch_id": batch_id,
    }
    for kind in ("input", "cache_write", "cache_read", "output"):
        reported = [
            attempt["tokens"][kind] for attempt in attempts if attempt["tokens"][kind] is not None
        ]
        row[f"{kind}_tokens"] = sum(reported) if reported else None
    if fields is not None:
        correct = sum(field["result"] == "correct" for field in fields)
        row |= _score_columns(correct, len(fields))
        row["field_scores"] = json.dumps(fields)
        row["correct_fields_when_run"], row["fields_when_run"] = correct, len(fields)
    return row


def _score_columns(correct: int, fields: int) -> dict[str, Any]:
    return {
        "correct_fields": correct,
        "fields": fields,
        "score": round(Decimal(correct) / fields, 6),
        "passed": correct == fields,
    }


def _evaluator(judge_model: str | None) -> str:
    return (
        "reviewer's rulings" if judge_model is None else f"reviewer's rulings, judge {judge_model}"
    )


def _contract_sha256(case: dict[str, Any]) -> dict[str, str]:
    """The checksums of the files the model read. Runs before contract_sha256 was saved listed
    every file in the case's folder, so the case's own files are taken out."""
    if "contract_sha256" in case:
        return case["contract_sha256"]
    not_sent = (DESCRIPTION_FILE, REVIEWED_ANSWER_FILE, JUDGE_DECISIONS_FILE)
    return {name: sha for name, sha in case["file_sha256"].items() if name not in not_sent}


def _text_if_unchanged(saved: str | None, todays: str, sha256: str) -> str | None:
    """The text with this checksum: the one the run saved, or today's. None when neither is."""
    for text in (saved, todays):
        if text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() == sha256:
            return text
    return None


def _insert(conn: Any, table: str, row: dict[str, Any]) -> None:
    """Insert one row. The table and column names are this module's own, never input."""
    columns = ", ".join(row)
    values = ", ".join(f"%({column})s" for column in row)
    conn.execute(f"INSERT INTO sunstone.{table} ({columns}) VALUES ({values})", row)


# --- checking a stored run against its own totals -------------------------------------------

STORED_TOTALS_SQL = """
SELECT
    count(*) AS results,
    count(fields_when_run) AS extractions_scored,
    coalesce(sum(correct_fields_when_run), 0) AS correct_fields,
    coalesce(sum(fields_when_run), 0) AS fields,
    count(*) FILTER (WHERE correct_fields_when_run = fields_when_run) AS fully_correct,
    count(*) FILTER (WHERE outcome = 'call_failed') AS calls_failed,
    count(*) FILTER (WHERE outcome = 'did_not_fit') AS packets_that_did_not_fit,
    sum(input_tokens) AS input_tokens,
    sum(cache_write_tokens) AS cache_write_tokens,
    sum(cache_read_tokens) AS cache_read_tokens,
    sum(output_tokens) AS output_tokens,
    CASE WHEN count(*) = count(calculated_cost_usd)
        THEN coalesce(sum(calculated_cost_usd), 0) END AS total_cost_usd
FROM sunstone.fact_evaluation
WHERE eval_run_id = %s
"""


def _check_totals(conn: Any, saved: SavedRun) -> None:
    """Raise when the rows just written do not add up to the run's own summary."""
    summary = saved.run["summary"]
    tokens, cost = summary["total_tokens"], summary["total_cost_usd"]
    expected = {
        "results": len(saved.results),
        "extractions_scored": summary["extractions_scored"],
        "correct_fields": summary["correct_fields"],
        "fields": sum(
            summary[f"{result}_fields"] for result in ("correct", "wrong", "missing", "extra")
        ),
        "fully_correct": summary["fully_correct"],
        "calls_failed": summary["calls_failed"],
        "packets_that_did_not_fit": summary["packets_that_did_not_fit"],
        **{f"{kind}_tokens": count for kind, count in tokens.items()},
        "total_cost_usd": None if cost is None else Decimal(cost),
    }
    cursor = conn.execute(STORED_TOTALS_SQL, (saved.run_id,))
    names = [column.name for column in cursor.description]
    stored = dict(zip(names, cursor.fetchone(), strict=True))
    different = [
        f"{name} {stored[name]} in the rows, {expected[name]} in {RUN_FILE}"
        for name in names
        if stored[name] != expected[name]
    ]
    if different:
        raise UnusableRunError(
            f"Run {saved.run_id} was not loaded: its rows do not add up to its own totals: "
            + "; ".join(different)
        )


# --- scoring the stored answers again -------------------------------------------------------

STORED_ANSWERS_SQL = """
SELECT
    e.evaluation_id, e.case_id, e.outcome, e.contract_sha256, e.extraction, e.field_scores,
    e.wording_meanings, e.correct_fields_by_exact_wording, e.fields_by_exact_wording,
    e.not_comparable_because, e.score_event_id_when_run, r.model_id
FROM sunstone.fact_evaluation AS e
JOIN sunstone.eval_run AS r USING (eval_run_id)
ORDER BY r.started_at, e.case_id, e.repetition
"""
FIELD_SCORES = TypeAdapter(tuple[FieldScore, ...])
MEANINGS = TypeAdapter(tuple[WordingMeaning, ...])


@dataclass(frozen=True)
class CurrentScore:
    """What an answer scores today, or why it cannot be scored."""

    by_meaning: CaseScore | None
    by_exact_wording: CaseScore | None
    meanings: tuple[WordingMeaning, ...]
    not_comparable_because: str | None = None


def _score_stored_answers_again(
    conn: Any,
    cases: LoadedCases,
    judge: WordingJudge,
    judge_calls: RecordedModelClient,
    provenance_run: ProvenanceRun,
) -> tuple[int, int]:
    """Bring every stored score up to date. Returns the answers scored, and the rows changed. A
    row whose score, rulings and comparability are the same is not touched."""
    cursor = conn.execute(STORED_ANSWERS_SQL)
    names = [column.name for column in cursor.description]
    answers = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    cases_by_id = {case.case_id: case for case in cases.cases}
    needed = {answer["case_id"] for answer in answers} & set(cases_by_id)
    decisions = {
        case_id: SavedJudgeDecisions.for_case(cases_by_id[case_id], judge) for case_id in needed
    }
    judge_event_ids: dict[str, list[str]] = {case_id: [] for case_id in needed}
    judged = scored = 0
    changed: dict[str, list[tuple[dict[str, Any], CurrentScore]]] = {}
    for answer in answers:
        case_id = answer["case_id"]
        case = cases_by_id.get(case_id)
        if case is not None:
            judge_calls.what_it_is_asked = asked_about(case, "judge wordings")
        current = _current_score(answer, case, decisions.get(case_id))
        if case is not None:
            judge_event_ids[case_id] += judge_calls.take_event_ids()
        if current is None:
            continue  # the model was not measured, and nothing about the case changes that
        scored += current.by_meaning is not None
        judged += len(current.meanings)
        if _is_different(answer, current):
            changed.setdefault(case_id, []).append((answer, current))
    for case_id, rows in changed.items():
        _save_scores(
            conn,
            cases_by_id.get(case_id),
            decisions.get(case_id),
            judge,
            judge_event_ids.get(case_id, []),
            provenance_run,
            rows,
        )
    rows_changed = sum(len(rows) for rows in changed.values())
    logger.info(
        "Scored %d stored answer(s) again with today's reviewed answers and rulings (%d names and "
        "units decided by you or the judge); updated %d row(s) in %s.",
        scored,
        judged,
        rows_changed,
        DESTINATION_TABLE,
    )
    return scored, rows_changed


def _current_score(
    answer: dict[str, Any],
    case: ContractEvaluationCase | None,
    decisions: SavedJudgeDecisions | None,
) -> CurrentScore | None:
    """The answer's score today. None when the model never answered, such as a failed call."""
    refused = answer["outcome"] in NO_ACCEPTED_ANSWER
    if answer["extraction"] is None and not refused:
        return None
    reason = _why_not_comparable(answer, case)
    if reason is not None:
        return CurrentScore(None, None, (), reason)
    if refused:
        score = score_refusal(case.reviewed_answer)
        return CurrentScore(score, score, ())
    try:
        extraction = ContractExtraction.model_validate(answer["extraction"])
    except ValidationError:
        logger.warning(
            "The stored answer %s breaks today's ontology, so it cannot be scored again.",
            answer["evaluation_id"],
            exc_info=True,
        )
        return CurrentScore(None, None, (), "the answer breaks a rule added since this run")
    meanings = wording_meanings(case, extraction, decisions, written_by=answer["model_id"])
    return CurrentScore(
        score_extraction(case.reviewed_answer, extraction, meanings),
        score_extraction(case.reviewed_answer, extraction),
        meanings,
    )


def _why_not_comparable(answer: dict[str, Any], case: ContractEvaluationCase | None) -> str | None:
    if case is None:
        return "the folder of cases has no reviewed case with this ID"
    then, now = answer["contract_sha256"], case.contract_sha256
    if then == now:
        return None
    files = sorted(name for name in then.keys() | now.keys() if then.get(name) != now.get(name))
    return f"{', '.join(files)} changed since this run"


def _is_different(answer: dict[str, Any], current: CurrentScore) -> bool:
    if current.not_comparable_because != answer["not_comparable_because"]:
        return True
    if current.by_meaning is None:
        return False
    exact = (answer["correct_fields_by_exact_wording"], answer["fields_by_exact_wording"])
    stored_scores = (
        None
        if answer["field_scores"] is None
        else FIELD_SCORES.validate_python(answer["field_scores"])
    )
    return (
        stored_scores != current.by_meaning.field_scores
        or MEANINGS.validate_python(answer["wording_meanings"]) != current.meanings
        or exact != _counts(current.by_exact_wording)
    )


def _counts(score: CaseScore) -> tuple[int, int]:
    return score.correct, len(score.field_scores)


def _save_scores(
    conn: Any,
    case: ContractEvaluationCase | None,
    decisions: SavedJudgeDecisions | None,
    judge: WordingJudge,
    judge_event_ids: Sequence[str],
    provenance_run: ProvenanceRun,
    rows: list[tuple[dict[str, Any], CurrentScore]],
) -> None:
    """Update one case's changed rows, and record the calculation they came from."""
    earlier = [
        str(answer["score_event_id_when_run"])
        for answer, _ in rows
        if answer["score_event_id_when_run"] is not None
    ]
    event = provenance_run.record_event(
        event_type="calculation",
        provider="sunstone",
        source="sunstone.contract_evaluation.scoring",
        destination=DESTINATION_TABLE,
        status="success",
        row_count=len(rows),
        request_parameters={
            "SourceSystem": EVALUATION_SOURCE_SYSTEM,
            "Purpose": "score stored extractions again",
            "CaseId": rows[0][0]["case_id"],
            **({} if case is None else {"ContractSha256": case.contract_sha256}),
            **({} if case is None else scored_against(case, decisions)),
        },
        inputs=(*earlier, *judge_event_ids),
    )
    scored_at = datetime.now(UTC)
    for answer, current in rows:
        changes: dict[str, Any] = {"not_comparable_because": current.not_comparable_because}
        if current.by_meaning is not None:
            correct_exact, fields_exact = _counts(current.by_exact_wording)
            changes |= _score_columns(*_counts(current.by_meaning)) | {
                "field_scores": FIELD_SCORES.dump_json(current.by_meaning.field_scores).decode(),
                "wording_meanings": MEANINGS.dump_json(current.meanings).decode(),
                "correct_fields_by_exact_wording": correct_exact,
                "fields_by_exact_wording": fields_exact,
                "evaluator_name": _evaluator(judge.model),
                "evaluated_at": scored_at,
                "score_event_id": event.event_id,
            }
        assignments = ", ".join(f"{column} = %({column})s" for column in changes)
        conn.execute(
            f"UPDATE {DESTINATION_TABLE} SET {assignments} "
            "WHERE evaluation_id = %(evaluation_id)s",
            changes | {"evaluation_id": answer["evaluation_id"]},
        )


def _record_load(
    provenance_run: ProvenanceRun,
    saved: SavedRun,
    seconds: float,
    error: BaseException | None = None,
) -> None:
    """Record the load. It belongs to the evaluation run it loads, so it carries that run's ID
    whichever command loaded it."""
    record_file_load(
        replace(provenance_run, run_id=saved.run_id),
        source_path=saved.folder / RESULTS_FILE,
        destination_table=DESTINATION_TABLE,
        source_system=EVALUATION_SOURCE_SYSTEM,
        snapshot_key=saved.run_id,
        dataset="contract extraction evaluation",
        focus_version=None,
        billing_period=None,
        row_count=None if error else len(saved.results),
        duration_seconds=seconds,
        error=error,
    )
