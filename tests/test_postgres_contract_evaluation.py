"""Evaluation runs loaded into PostgreSQL, on a disposable database.

Set SUNSTONE_TEST_DATABASE_URL to an admin connection whose role may create databases. The
supplied database is never modified. The runs use stand-in models and the sample case. Expected
figures are worked out by hand: the sample's reviewed answer has 66 fields, and each stand-in
call is 1,000 new input tokens and 200 output tokens, $0.0002.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("anthropic")
import anthropic  # noqa: E402
from company_database import company_database  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from sample_contract_case import SAMPLE_CASE, copy_sample_case  # noqa: E402
from stand_in_claude import StandInClaudeClient  # noqa: E402
from stand_in_judge import StandInJudgeModel  # noqa: E402
from test_contract_evaluation_run import (  # noqa: E402
    CONFIG,
    REVIEWED,
    api_error,
    breaks_a_rule,
    run_with,
    wrong_billing_frequency,
)
from typer.testing import CliRunner  # noqa: E402

from sunstone import cli  # noqa: E402
from sunstone.config import REPO_ROOT, Settings  # noqa: E402
from sunstone.contract_evaluation import evaluate_command  # noqa: E402
from sunstone.contract_evaluation.accuracy_report import (  # noqa: E402
    accuracy_report,
    read_evaluated_runs,
)
from sunstone.contract_evaluation.cases import load_evaluation_cases  # noqa: E402
from sunstone.contract_evaluation.stored_runs import (  # noqa: E402
    UnusableRunError,
    check_evaluation_tables_exist,
    load_evaluation_runs,
)
from sunstone.contract_evaluation.wording_judge import WordingJudge  # noqa: E402
from sunstone.data_access.sunstone_data import PostgresSunstoneData  # noqa: E402
from sunstone.db import initialize_database  # noqa: E402
from sunstone.metric_core.contract_accuracy import accuracy_trend  # noqa: E402
from sunstone.provenance import (  # noqa: E402
    ProvenanceRun,
    load_provenance_events,
    read_provenance_events,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

FIELDS = 66
VENDOR = REVIEWED["service_provider_name"]


@pytest.fixture(scope="module")
def database_url():
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    name = sql.Identifier("sunstone_test_" + uuid4().hex)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            url = make_conninfo(admin_dsn, dbname=name._obj[0])
            initialize_database(Settings(database_url=url, sql_dir=REPO_ROOT / "sql"))
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


@pytest.fixture
def conn(database_url):
    """The module's disposable database, emptied of earlier tests' runs."""
    with psycopg.connect(database_url) as connection:
        connection.execute("TRUNCATE sunstone.ingestion_batch, sunstone.dim_use_case CASCADE")
        connection.commit()
        yield connection


@pytest.fixture
def cases_folder(tmp_path: Path) -> Path:
    copy_sample_case(tmp_path / "cases")
    return tmp_path / "cases"


def judge(same_as=None) -> WordingJudge:
    return WordingJudge(StandInJudgeModel(same_as), model_digest="build-1")


def make_run(cases_folder: Path, tmp_path: Path, answers, **options):
    options.setdefault("judge", judge())
    run, _ = run_with(load_evaluation_cases(cases_folder), tmp_path, answers, **options)
    return run


def load(conn, tmp_path: Path, cases_folder: Path, *runs, the_judge=None, **options):
    return load_evaluation_runs(
        conn,
        [getattr(run, "folder", run) for run in runs],
        load_evaluation_cases(cases_folder),
        the_judge or judge(),
        ProvenanceRun.start(tmp_path / "events.jsonl"),
        **options,
    )


def rows(conn, query: str, *parameters) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(query, parameters).fetchall()


def extractions(conn) -> list[dict]:
    return rows(
        conn,
        "SELECT * FROM sunstone.fact_evaluation ORDER BY evaluated_at, eval_run_id, repetition",
    )


def everything_stored(conn) -> list[list[dict]]:
    return [
        rows(conn, f"SELECT * FROM sunstone.{table} ORDER BY 1")
        for table in ("eval_run", "fact_evaluation", "ingestion_batch", "dim_use_case")
    ]


def reworded_vendor() -> dict:
    answer = copy.deepcopy(REVIEWED)
    answer["service_provider_name"] = "Example AI"
    return answer


def add_to_case_toml(cases_folder: Path, text: str) -> None:
    path = cases_folder / SAMPLE_CASE.name / "case.toml"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


ACCEPT_THE_REWORDED_VENDOR = f"""
[[accepted_wordings]]
field = "service_provider_name"
reviewed = "{VENDOR}"
accepted = ["Example AI"]
"""


# --- storing a run -------------------------------------------------------------------------


def test_a_run_is_stored_with_its_totals(conn, cases_folder, tmp_path):
    # Right; one field wrong; refused after three attempts; a failed call.
    answers = [REVIEWED, wrong_billing_frequency(), *[breaks_a_rule()] * 3, api_error()]
    run = make_run(cases_folder, tmp_path, answers, repetitions=4)

    outcome = load(conn, tmp_path, cases_folder, run)

    [stored_run] = rows(conn, "SELECT * FROM sunstone.eval_run")
    right, one_wrong, refused, failed = extractions(conn)
    summary = json.loads((run.folder / "run.json").read_text(encoding="utf-8"))["summary"]
    assert (outcome.loaded, outcome.rows_loaded, outcome.scores_changed) == ((run.run_id,), 4, 0)
    assert stored_run["model_id"] == "claude-haiku-5-5"
    assert stored_run["workload_id"] == "WL-CONTRACT-EXTRACTION-CLAUDE"
    assert stored_run["instructions"] is not None
    assert stored_run["answer_schema"] is not None
    assert stored_run["summary_when_run"] == summary
    assert [(row["correct_fields"], row["fields"]) for row in (right, one_wrong, refused)] == [
        (66, FIELDS),
        (65, FIELDS),
        (0, FIELDS),
    ]
    assert right["passed"] and not one_wrong["passed"]
    assert one_wrong["score"] == Decimal("0.984848")  # 65 / 66
    assert refused["attempts"] == 3
    assert refused["calculated_cost_usd"] == Decimal("0.0006")
    assert (refused["input_tokens"], refused["output_tokens"]) == (3000, 600)
    # Not measured is not a zero score.
    assert (failed["outcome"], failed["fields"], failed["score"]) == ("call_failed", None, None)
    assert right["cost_evidence_class"] == "CALCULATED"
    assert right["contract_source"] == "Fictional."


def test_a_batch_names_the_file_the_rows_came_from(conn, cases_folder, tmp_path):
    run = make_run(cases_folder, tmp_path, [REVIEWED])
    load(conn, tmp_path, cases_folder, run)

    [batch] = rows(conn, "SELECT * FROM sunstone.ingestion_batch")
    [row] = extractions(conn)

    assert (batch["domain"], batch["record_count"]) == ("evaluation", 1)
    assert row["ingestion_batch_id"] == batch["ingestion_batch_id"]
    [loaded] = [
        event
        for event in read_provenance_events(tmp_path / "events.jsonl")
        if event.event_type == "file_load"
    ]
    assert (loaded.sha256, loaded.run_id) == (batch["source_sha256"], run.run_id)


def test_a_stored_score_leads_back_to_the_contracts_checksum(conn, cases_folder, tmp_path):
    load(conn, tmp_path, cases_folder, make_run(cases_folder, tmp_path, [REVIEWED]))
    load_provenance_events(conn, tmp_path / "events.jsonl")

    found = rows(
        conn,
        """
        WITH RECURSIVE steps AS (
            SELECT p.* FROM sunstone.provenance_events AS p
            JOIN sunstone.fact_evaluation AS e ON e.score_event_id = p.event_id
            UNION
            SELECT p.* FROM sunstone.provenance_events AS p
            JOIN steps ON p.event_id::text = ANY(steps.inputs)
        )
        SELECT event_type, request_parameters -> 'ContractSha256' AS contract FROM steps
        ORDER BY event_type
        """,
    )

    [row] = extractions(conn)
    assert [step["event_type"] for step in found] == [
        "api_request",
        "calculation",
        "transformation",
    ]
    assert all(step["contract"] == row["contract_sha256"] for step in found)


def test_loading_a_run_twice_changes_nothing(conn, cases_folder, tmp_path):
    run = make_run(
        cases_folder, tmp_path, [reworded_vendor(), *[breaks_a_rule()] * 3], repetitions=2
    )
    load(conn, tmp_path, cases_folder, run)
    before = everything_stored(conn)

    outcome = load(conn, tmp_path, cases_folder, run)

    assert (outcome.loaded, outcome.already_stored) == ((), (run.run_id,))
    assert (outcome.rows_loaded, outcome.scores_changed) == (0, 0)
    assert everything_stored(conn) == before


def test_a_results_file_changed_after_the_run_is_refused(conn, cases_folder, tmp_path):
    run = make_run(cases_folder, tmp_path, [REVIEWED])
    with (run.folder / "results.jsonl").open("a", encoding="utf-8") as file:
        file.write("{}\n")

    with pytest.raises(UnusableRunError, match="changed since the run"):
        load(conn, tmp_path, cases_folder, run)


def test_rows_that_do_not_add_up_to_the_runs_totals_are_not_stored(conn, cases_folder, tmp_path):
    good = make_run(cases_folder, tmp_path, [REVIEWED])
    bad = make_run(cases_folder, tmp_path, [REVIEWED])
    run_file = bad.folder / "run.json"
    saved = json.loads(run_file.read_text(encoding="utf-8"))
    saved["summary"]["correct_fields"] = 60
    run_file.write_text(json.dumps(saved), encoding="utf-8")

    with pytest.raises(UnusableRunError, match="correct_fields 66 in the rows, 60"):
        load(conn, tmp_path, cases_folder, good, bad)

    assert everything_stored(conn) == [[], [], [], []]  # the good run neither: one transaction
    last = read_provenance_events(tmp_path / "events.jsonl")[-1]
    assert (last.event_type, last.status) == ("file_load", "failure")


def test_a_run_saved_before_wordings_were_judged_can_be_loaded(conn, cases_folder, tmp_path):
    """The first runs' files lack what later runs save. Their checksums still identify it."""
    run = make_run(cases_folder, tmp_path, [reworded_vendor()], judge=None)
    make_like_the_first_runs(run.folder)

    load(conn, tmp_path, cases_folder, run, the_judge=judge({"Example AI": VENDOR}))

    [stored_run] = rows(conn, "SELECT * FROM sunstone.eval_run")
    [row] = extractions(conn)
    assert stored_run["judge_settings"] is None
    assert stored_run["instructions"] is not None  # unchanged since, so today's text is it
    assert list(row["contract_sha256"]) == ["order_form.md"]
    # Scored again with the judge, beside the score the run gave itself.
    assert (row["correct_fields_when_run"], row["correct_fields"]) == (65, 66)
    assert row["correct_fields_by_exact_wording"] == 65


def make_like_the_first_runs(folder: Path) -> None:
    result = json.loads((folder / "results.jsonl").read_text(encoding="utf-8"))
    for key in ("by_exact_wording", "wording_meanings", "score_event_id"):
        del result[key]
    content = (json.dumps(result) + "\n").encode()
    (folder / "results.jsonl").write_bytes(content)
    saved = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    for key in ("system_prompt", "schema", "judge"):
        del saved[key]
    del saved["cases"][0]["contract_sha256"]

    saved["files"]["results.jsonl"]["sha256"] = hashlib.sha256(content).hexdigest()
    (folder / "run.json").write_text(json.dumps(saved), encoding="utf-8")


# --- scoring stored answers again -----------------------------------------------------------


def test_a_ruling_changes_the_stored_score_and_keeps_the_first(conn, cases_folder, tmp_path):
    load(conn, tmp_path, cases_folder, make_run(cases_folder, tmp_path, [reworded_vendor()]))
    [before] = extractions(conn)
    add_to_case_toml(cases_folder, ACCEPT_THE_REWORDED_VENDOR)

    outcome = load(conn, tmp_path, cases_folder)

    [after] = extractions(conn)
    assert (before["correct_fields"], after["correct_fields"]) == (65, 66)
    assert after["correct_fields_when_run"] == 65
    assert (outcome.answers_scored, outcome.scores_changed) == (1, 1)
    assert after["score_event_id"] != before["score_event_id"]
    assert after["score_event_id_when_run"] == before["score_event_id"]
    assert after["extraction"] == before["extraction"]
    # The new score's event names the old one, so the trail still reaches the contract.
    events = {event.event_id: event for event in read_provenance_events(tmp_path / "events.jsonl")}
    assert str(before["score_event_id"]) in events[str(after["score_event_id"])].inputs
    # And scoring once more changes nothing.
    assert load(conn, tmp_path, cases_folder).scores_changed == 0


def test_an_answer_to_a_contract_that_changed_keeps_its_score_and_says_why(
    conn, cases_folder, tmp_path
):
    load(conn, tmp_path, cases_folder, make_run(cases_folder, tmp_path, [REVIEWED]))
    order_form = cases_folder / SAMPLE_CASE.name / "order_form.md"
    original = order_form.read_bytes()
    order_form.write_bytes(original + b"\nOne more line.\n")

    load(conn, tmp_path, cases_folder)

    [row] = extractions(conn)
    assert row["not_comparable_because"] == "order_form.md changed since this run"
    assert row["correct_fields"] == 66
    trend = accuracy_trend(read_evaluated_runs(conn))
    assert trend.points == ()
    assert "order_form.md changed" in trend.left_out[0].reason
    report = accuracy_report(read_evaluated_runs(conn))
    assert "the last score from before a change" in report
    assert "No run can be put in the trend yet." in report

    order_form.write_bytes(original)
    load(conn, tmp_path, cases_folder)

    assert extractions(conn)[0]["not_comparable_because"] is None


# --- the report ------------------------------------------------------------------------------


def test_the_report_shows_the_latest_run_and_one_line_per_run(conn, cases_folder, tmp_path):
    first = make_run(cases_folder, tmp_path, [REVIEWED])
    second = make_run(cases_folder, tmp_path, [wrong_billing_frequency(), REVIEWED], repetitions=2)
    outside = make_run(cases_folder, tmp_path, [REVIEWED])
    load(conn, tmp_path, cases_folder, first, second, outside)
    load(conn, tmp_path, cases_folder, outside, outside_trend_because="its prompt had answers")

    report = accuracy_report(read_evaluated_runs(conn))
    one_run = accuracy_report(read_evaluated_runs(conn), first.run_id, markdown=True)

    side_by_side, trend = report.split("Every run, oldest first")
    assert "99.2% (131 of 132)" in side_by_side  # 65 + 66 of 2 x 66
    assert "$0.000400" in side_by_side  # both extractions, for one fully right
    assert "too few to say that one model is better" in side_by_side
    assert trend.index(first.run_id) < trend.index(second.run_id)
    assert f"{outside.run_id} (claude-haiku-5-5, 100.0%): its prompt had answers" in trend
    assert "| Fields correct | 100.0% (66 of 66) |" in one_run
    assert "| Repetitions per contract | 1 |" in one_run
    assert second.run_id not in one_run


def test_an_unknown_run_is_refused_and_no_runs_is_said_plainly(conn, cases_folder, tmp_path):
    assert "No evaluation runs are stored" in accuracy_report(read_evaluated_runs(conn))
    load(conn, tmp_path, cases_folder, make_run(cases_folder, tmp_path, [REVIEWED]))

    with pytest.raises(ValueError, match="no stored evaluation run nope"):
        accuracy_report(read_evaluated_runs(conn), "nope")


# --- the commands ----------------------------------------------------------------------------


class JudgeServer(StandInJudgeModel):
    def prepare(self) -> dict:
        return {"model": self.model, "digest": "build-1"}


@pytest.fixture
def commands(cases_folder, tmp_path, monkeypatch):
    """Runs `sunstone contract ...` with a stand-in Claude and a stand-in judge."""
    claude = StandInClaudeClient([REVIEWED])
    claude.models = SimpleNamespace(
        retrieve=lambda model: SimpleNamespace(id=model, display_name="Stand-in")
    )
    monkeypatch.setattr(anthropic, "Anthropic", lambda: claude)
    monkeypatch.setattr(evaluate_command, "judge_model_client", lambda settings: JudgeServer())
    monkeypatch.setattr(evaluate_command, "RUNS_FOLDER", tmp_path / "runs")
    config = tmp_path / "config.toml"
    config.write_text(CONFIG, encoding="utf-8")

    def invoke(*arguments: str):
        return CliRunner().invoke(cli.app, ["contract", *arguments])

    return SimpleNamespace(invoke=invoke, claude=claude, config=("--config", str(config)))


def test_the_commands_store_a_run_and_report_it(
    conn, database_url, cases_folder, commands, monkeypatch
):
    monkeypatch.setenv("DATABASE_URL", database_url)
    evaluated = commands.invoke(
        "evaluate", str(cases_folder), "--model", "claude", "--repetitions", "2", *commands.config
    )
    scored_again = commands.invoke("eval-load", str(cases_folder), *commands.config)
    report = commands.invoke("eval-report")

    assert evaluated.exit_code == 0, evaluated.output
    assert "Stored run" in evaluated.output
    assert scored_again.exit_code == 0, scored_again.output
    assert "Scored 2 stored answer(s) again" in scored_again.output
    assert "100.0% (132 of 132)" in report.output
    [events] = rows(conn, "SELECT count(*) AS stored FROM sunstone.provenance_events")
    assert events["stored"] > 0


def test_a_run_kept_in_files_only_stores_nothing(
    conn, database_url, cases_folder, commands, monkeypatch
):
    monkeypatch.setenv("DATABASE_URL", database_url)
    for option in ("--no-load", "--no-judge"):
        result = commands.invoke(
            "evaluate", str(cases_folder), "--model", "claude", option, *commands.config
        )
        assert result.exit_code == 0, result.output
        assert "Not stored in PostgreSQL" in result.output

    assert everything_stored(conn) == [[], [], [], []]


def test_no_model_is_called_when_the_database_cannot_take_the_run(cases_folder, commands):
    # The tests' DATABASE_URL cannot be connected to.
    result = commands.invoke("evaluate", str(cases_folder), "--model", "claude", *commands.config)

    assert result.exit_code == 1
    assert commands.claude.requests == []


def test_a_database_without_the_tables_is_refused_with_what_to_do():
    without_tables = SimpleNamespace(
        execute=lambda query: SimpleNamespace(fetchone=lambda: (None,))
    )

    with pytest.raises(RuntimeError, match="sunstone db init"):
        check_evaluation_tables_exist(without_tables)


# --- the company's own figures ---------------------------------------------------------------


def test_loading_evaluations_changes_no_company_figure(cases_folder, tmp_path):
    with company_database(tmp_path / "company") as settings:
        before = company_figures(settings)
        run = make_run(cases_folder, tmp_path, [REVIEWED])
        with psycopg.connect(settings.database_url) as conn:
            load(conn, tmp_path, cases_folder, run)
            load_provenance_events(conn, tmp_path / "events.jsonl")

        assert company_figures(settings) == before


def company_figures(settings: Settings) -> dict[str, str]:
    data = PostgresSunstoneData(settings.database_url, "the disposable database")
    frames = {
        "charges": data.charges(),
        "billing months": data.billing_months(),
        "provenance": data.provenance_summary(),
        **data.company_tables(),
    }
    figures = {name: frame.to_csv(index=False) for name, frame in frames.items()}
    # The snapshot is part of every result ID, and says whether an earlier answer is current.
    return figures | {"data snapshot": data.snapshot().version}
