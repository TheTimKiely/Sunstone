"""Advancing the example company week by week: append-only, repeatable, and traceable.

The company's seed is written to company.json first, as after the first run, so the test does
not repeat the seed search (which simulates the whole history for each seed tried).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from sunstone.company_simulation.advance import advance_company
from sunstone.company_simulation.files import weeks_directory, write_company
from sunstone.provenance import ProvenanceRun, read_provenance_events

COMPANY_SEED = 20261143  # the seed the company's committed test data was made with
FIXTURE = Path(__file__).parent / "data" / "example_company"


@pytest.fixture(scope="module")
def advanced(tmp_path_factory: pytest.TempPathFactory):
    """A company advanced to the week ending 22 November 2026, then a week later."""
    root = tmp_path_factory.mktemp("company")
    write_company(
        root / "raw",
        {
            "label": "test",
            "seed": COMPANY_SEED,
            "seeds_tried": [COMPANY_SEED],
            "seed_rule": "test",
        },
    )
    run = ProvenanceRun.start(root / "events.jsonl")
    first = advance_company(root / "raw", root / "prepared", run, pd.Timestamp("2026-11-24 09:00"))
    files_after_first = _fingerprints(weeks_directory(root / "raw"))
    again = advance_company(root / "raw", root / "prepared", run, pd.Timestamp("2026-11-25 09:00"))
    later = advance_company(root / "raw", root / "prepared", run, pd.Timestamp("2026-12-02 09:00"))
    return root, first, again, later, files_after_first


def _fingerprints(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def test_the_first_run_simulates_from_the_warm_up_to_the_last_complete_week(advanced) -> None:
    _, first, _, _, _ = advanced

    assert first.weeks_added[0] == "2025-W36"  # eight weeks before 1 November 2025
    assert first.weeks_added[-1] == "2026-W47"  # the week ending Sunday 22 November 2026


def test_it_assembles_the_committed_test_company(advanced) -> None:
    _, first, _, _, _ = advanced

    for path in sorted(FIXTURE.glob("*.csv")):
        assert (first.company_directory / path.name).read_bytes() == path.read_bytes().replace(
            b"\r\n", b"\n"
        ), path.name


def test_running_again_in_the_same_week_adds_nothing(advanced) -> None:
    _, _, again, _, _ = advanced

    assert again.weeks_added == []
    assert again.company_directory is None


def test_a_week_later_only_that_week_is_added_and_earlier_weeks_are_unchanged(advanced) -> None:
    root, _, _, later, files_after_first = advanced
    files_now = _fingerprints(weeks_directory(root / "raw"))

    assert later.weeks_added == ["2026-W48"]
    assert {name: files_now[name] for name in files_after_first} == files_after_first
    assert all(name.startswith("2026-W48/") for name in set(files_now) - set(files_after_first))


def test_work_in_progress_at_the_cut_off_is_open_with_no_outcome_yet(advanced) -> None:
    _, first, _, _, _ = advanced
    tasks = pd.read_csv(first.company_directory / "tasks.csv", dtype=str, keep_default_na=False)
    open_tasks = tasks[tasks["quality_status"] == "in_progress"]

    assert len(open_tasks) > 0
    assert (open_tasks["created_at"] < "2026-11-23").all()
    assert (open_tasks[["completed_at", "hands_on_hours", "quality_score"]] == "").all().all()


def test_every_assembled_table_traces_back_to_the_weeks_it_came_from(advanced) -> None:
    root, first, _, _, _ = advanced
    events = {event.event_id: event for event in read_provenance_events(root / "events.jsonl")}
    tasks_path = str(first.company_directory / "tasks.csv")
    assembly = next(
        event
        for event in events.values()
        if event.event_type == "transformation" and event.destination == tasks_path
    )
    generations = [events[event_id] for event_id in assembly.inputs]

    assert len(generations) == 64  # one tasks file per week
    assert {event.event_type for event in generations} == {"file_generation"}
    assert {event.request_parameters["CompanySeed"] for event in generations} == {COMPANY_SEED}
    summary = json.loads((first.company_directory / "generation_summary.json").read_text("utf-8"))
    assert summary["weeks_through"] == "2026-W47"


def test_the_generation_summary_records_each_use_cases_verdict(advanced) -> None:
    _, first, _, _, _ = advanced
    summary = json.loads((first.company_directory / "generation_summary.json").read_text("utf-8"))
    committed = json.loads((FIXTURE / "generation_summary.json").read_text("utf-8"))

    assert summary["seed_rule"] == "test"
    assert summary["use_cases"] == committed["use_cases"]
