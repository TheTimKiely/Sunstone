"""`sunstone example load-teams`: the example company's divisions, projects and use cases
alone, for an install whose real charges are attributed to the example company's teams.

Nothing else of the example company comes with them: no people, operations or charges, and no
realization rates, which belong to one seed's simulation.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from sunstone.config import REPO_ROOT
from sunstone.example_company import load_example_teams, write_example_teams
from sunstone.provenance import ProvenanceRun, read_provenance_events

# The company as `sunstone example advance` assembled it: the expected teams.
ASSEMBLED_COMPANY = REPO_ROOT / "tests" / "data" / "example_company"
TEAM_FILES = ("divisions.csv", "projects.csv", "use_cases.csv")


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_the_teams_are_the_example_companys_without_realization_rates(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    directory = write_example_teams(tmp_path / "prepared", run)

    assert sorted(path.name for path in directory.glob("*.csv")) == sorted(TEAM_FILES)
    assert read_rows(directory / "divisions.csv") == read_rows(ASSEMBLED_COMPANY / "divisions.csv")
    assert read_rows(directory / "projects.csv") == read_rows(ASSEMBLED_COMPANY / "projects.csv")
    expected_use_cases = [
        {**row, "realization_rate": ""} for row in read_rows(ASSEMBLED_COMPANY / "use_cases.csv")
    ]
    assert read_rows(directory / "use_cases.csv") == expected_use_cases


def test_writing_the_teams_records_where_each_file_came_from(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    directory = write_example_teams(tmp_path / "prepared", run)

    events = read_provenance_events(tmp_path / "events.jsonl")
    assert sorted(event.destination for event in events) == sorted(
        str(directory / name) for name in TEAM_FILES
    )
    assert all(event.event_type == "transformation" for event in events)


class RecordingConnection:
    """Keeps every statement, so a test can see which tables a load wrote to."""

    autocommit = False

    def __init__(self) -> None:
        self.statements: list[tuple[str, list[dict[str, Any]]]] = []
        self.committed = False

    def execute(self, query: str, params: Any = None) -> None:
        self.statements.append((query, [params] if params else []))

    def cursor(self) -> RecordingConnection:
        return self

    def __enter__(self) -> RecordingConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, query: str, records: list[dict[str, Any]]) -> None:
        self.statements.append((query, list(records)))

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        raise AssertionError("the load should not fail")

    def tables_written(self) -> set[str]:
        tables = set()
        for query, _ in self.statements:
            words = query.split()
            if "INTO" in words:
                tables.add(words[words.index("INTO") + 1])
        return tables

    def records_for(self, table: str) -> list[dict[str, Any]]:
        return [
            record
            for query, records in self.statements
            if f"INTO {table}" in " ".join(query.split())
            for record in records
        ]


def test_loading_the_teams_writes_only_the_team_tables(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    directory = write_example_teams(tmp_path / "prepared", run)
    conn = RecordingConnection()

    loaded = load_example_teams(conn, directory, run)

    assert conn.committed
    assert conn.tables_written() == {
        "sunstone.ingestion_batch",
        "sunstone.dim_division",
        "sunstone.dim_project",
        "sunstone.dim_use_case",
    }
    assert [(file.file_name, file.row_count) for file in loaded] == [
        ("divisions.csv", len(read_rows(ASSEMBLED_COMPANY / "divisions.csv"))),
        ("projects.csv", len(read_rows(ASSEMBLED_COMPANY / "projects.csv"))),
        ("use_cases.csv", len(read_rows(ASSEMBLED_COMPANY / "use_cases.csv"))),
    ]
    assert {
        record["realization_rate"] for record in conn.records_for("sunstone.dim_use_case")
    } == {None}


def test_each_loaded_team_file_has_a_file_load_event(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    directory = write_example_teams(tmp_path / "prepared", run)

    load_example_teams(RecordingConnection(), directory, run)

    loads = [
        event
        for event in read_provenance_events(tmp_path / "events.jsonl")
        if event.event_type == "file_load"
    ]
    assert sorted(event.destination for event in loads) == [
        "sunstone.dim_division",
        "sunstone.dim_project",
        "sunstone.dim_use_case",
    ]
