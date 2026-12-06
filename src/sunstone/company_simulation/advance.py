"""Bring the example company up to the last complete week, and assemble its tables.

    sunstone example advance

1. The first time, the company's seed is chosen: the whole history is simulated seed by seed,
   from FIRST_RANDOM_SEED, until the dashboard's own savings calculations give at least two use
   cases that pay for themselves and two that cost more than they save, each pair in different
   divisions (the verdict rule). The seed, the seeds tried and the rule are kept in
   data/raw/synthetic/company.json; the seed is never chosen again.
2. Every complete week not yet simulated is simulated from the state the week before left, and
   written to data/raw/synthetic/weeks/<week>/ with its state. Each file gets a file_generation
   provenance event: the company seed, the week, the checksum of the state it started from and of
   the simulation's code, so any week can be reproduced and checked.
3. The weeks are assembled into the company's tables (assembly.py), written to
   data/prepared/synthetic/<time>/ with a transformation provenance event per table, linked to the
   weekly files it was made from, and a generation_summary.json with each use case's verdict.

Weeks already written are never changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import DECLINING, IMPROVING, UseCaseDrivers
from sunstone.company_simulation.assembly import COMPANY_TABLE_NAMES, assemble_company
from sunstone.company_simulation.calendar import Week, last_complete_week
from sunstone.company_simulation.company import SYNTHETIC_DATA_LABEL, typical_hands_on_hours
from sunstone.company_simulation.context import PENDING
from sunstone.company_simulation.files import (
    as_text_table,
    read_company,
    read_table,
    week_folders,
    weeks_directory,
    write_company,
    write_table,
)
from sunstone.company_simulation.parameters import Parameters, load_parameters
from sunstone.company_simulation.state import (
    STATE_FILE_NAME,
    SimulationState,
    load_state,
    save_state,
)
from sunstone.company_simulation.use_cases import USE_CASES
from sunstone.company_simulation.week import (
    VALUE_DRIVERS,
    WeekResult,
    simulate_week,
    start_simulation,
)
from sunstone.provenance import ProvenanceRun, events_that_wrote_files, record_file_generation

logger = logging.getLogger(__name__)

PACKAGE_DIRECTORY = Path(__file__).resolve().parent
DASHBOARD_DIRECTORY = PACKAGE_DIRECTORY.parents[1] / "workloads" / "metrics_dashboard"
SIMULATION_NAME = "sunstone.company_simulation"
GENERATION_SUMMARY_FILE_NAME = "generation_summary.json"
ASSEMBLY_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
VERDICT_RULE = (
    "At least two use cases pay for themselves and at least two cost more than they save, each "
    "pair in different divisions, by the dashboard's savings minus AI cost and how sure."
)


@dataclass(frozen=True)
class AdvanceResult:
    company_seed: int
    weeks_added: list[str]
    company_directory: Path | None  # the assembled tables; None when nothing new was assembled


def simulation_version() -> str:
    """A checksum of the simulation's code and parameters: the same version and seed give the
    same data."""
    digest = hashlib.sha256()
    for path in sorted([*PACKAGE_DIRECTORY.glob("*.py"), *PACKAGE_DIRECTORY.glob("*.toml")]):
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def advance_company(
    raw_data_directory: Path,
    prepared_data_directory: Path,
    provenance_run: ProvenanceRun,
    now: pd.Timestamp,
) -> AdvanceResult:
    """Simulate every complete week up to now that is not yet written, then assemble."""
    parameters = load_parameters()
    target = last_complete_week(now)
    company = read_company(raw_data_directory)
    folders = week_folders(raw_data_directory)
    chosen_weeks: list[tuple[WeekResult, SimulationState, str]] = []
    if company is None:
        company, chosen_weeks = choose_company_seed(target, parameters)
        write_company(raw_data_directory, company)
    if chosen_weeks:
        weeks = chosen_weeks
    else:
        state = (
            load_state(folders[-1] / STATE_FILE_NAME)
            if folders
            else start_simulation(company["seed"], parameters)
        )
        weeks = _simulate_until(state, target, parameters)
    for result, state, start_checksum in weeks:
        _write_week(
            raw_data_directory, result, state, start_checksum, company["seed"], provenance_run
        )
    added = [result.week.label for result, _, _ in weeks]
    logger.info(
        "The example company is up to week %s: %d weeks added (%s).",
        target.label,
        len(added),
        ", ".join(added) if added else "none",
    )
    if not added and _latest_assembly(prepared_data_directory) is not None:
        return AdvanceResult(company["seed"], added, None)
    directory = assemble_company_files(
        raw_data_directory, prepared_data_directory, company, provenance_run, parameters
    )
    return AdvanceResult(company["seed"], added, directory)


def _simulate_until(
    state: SimulationState, target: Week, parameters: Parameters
) -> list[tuple[WeekResult, SimulationState, str]]:
    """Every week from the state's next week up to and including target."""
    weeks = []
    while pd.Timestamp(state.next_week_start) <= target.start:
        start_checksum = state.checksum()
        result, state = simulate_week(state, parameters)
        weeks.append((result, state, start_checksum))
    return weeks


# --- Choosing the seed -----------------------------------------------------------------------


def choose_company_seed(
    target: Week, parameters: Parameters
) -> tuple[dict[str, Any], list[tuple[WeekResult, SimulationState, str]]]:
    """The first seed whose history meets the verdict rule, and that history's weeks."""
    calculations = _value_calculations()
    seeds_tried = []
    for seed in range(
        settings.FIRST_RANDOM_SEED, settings.FIRST_RANDOM_SEED + settings.MAXIMUM_SEEDS_TRIED
    ):
        seeds_tried.append(seed)
        started = time.perf_counter()
        weeks = _simulate_until(start_simulation(seed, parameters), target, parameters)
        drivers = _drivers(weeks[-1][1])
        tables = assemble_company(
            [
                {name: as_text_table(table) for name, table in result.tables.items()}
                for result, _, _ in weeks
            ],
            drivers,
            str(parameters.simulation.first_day_of_data),
            str(parameters.simulation.ai_period_start),
            open_tasks(weeks[-1][1]),
        )
        savings = _use_case_savings(tables)
        divisions_per_verdict = savings.groupby("verdict")["division_id"].nunique().to_dict()
        meets_rule = calculations.verdicts_meet_the_rule(savings)
        logger.info(
            "Seed %d %s the verdict rule (divisions per verdict: %s), %d weeks in %.1f seconds.",
            seed,
            "meets" if meets_rule else "does not meet",
            divisions_per_verdict,
            len(weeks),
            time.perf_counter() - started,
        )
        if meets_rule:
            company = {
                "label": SYNTHETIC_DATA_LABEL,
                "seed": seed,
                "seeds_tried": seeds_tried,
                "seed_rule": VERDICT_RULE,
                "chosen_with_weeks_through": target.label,
                "chosen_at": datetime.now(UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z"),
            }
            return company, weeks
    raise RuntimeError(
        f"No seed from {settings.FIRST_RANDOM_SEED} to {seeds_tried[-1]} met the verdict rule: "
        f"{VERDICT_RULE} Widen the ranges in value_driver_settings.py or raise "
        "MAXIMUM_SEEDS_TRIED."
    )


def seed_rule(company: dict[str, Any]) -> str:
    """The rule the company's seed was chosen by, as company.json records it. A company chosen
    before the verdict rule records the older value-level rule, under "level_rule"; its seed is
    never chosen again, so that is still the rule it was chosen by."""
    return company["seed_rule"] if "seed_rule" in company else company["level_rule"]


def open_tasks(state: SimulationState) -> list[dict[str, Any]]:
    """Tasks started before the state's next week but not yet completed: the simulation holds
    their completed rows until the week they finish."""
    cut_off = state.next_week_start
    return [
        item["row"]
        for item in state.records.get(PENDING, [])
        if item["table"] == "tasks" and item["row"]["created_at"] < cut_off
    ]


def _drivers(state: SimulationState) -> dict[str, UseCaseDrivers]:
    return {
        driver["use_case_id"]: UseCaseDrivers(**driver) for driver in state.records[VALUE_DRIVERS]
    }


def _value_calculations() -> Any:
    """The dashboard's value calculations, which import their neighbours by bare name."""
    if str(DASHBOARD_DIRECTORY) not in sys.path:
        sys.path.insert(0, str(DASHBOARD_DIRECTORY))
    import value_calculations  # noqa: PLC0415 - only importable once its folder is on the path

    return value_calculations


def _use_case_savings(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Each use case's savings minus AI cost, how sure, and verdict, by the dashboard's
    calculations, read from the tables as the dashboard reads its files."""
    calculations = _value_calculations()
    import ai_value_metrics  # noqa: PLC0415 - needs the dashboard folder on the path

    with tempfile.TemporaryDirectory() as directory:
        for name, table in tables.items():
            write_table(table, Path(directory) / f"{name}.csv")
        company = ai_value_metrics.load_input_tables(Path(directory))
    return calculations.use_case_savings(company)


# --- Writing weeks ---------------------------------------------------------------------------


def _write_week(
    raw_data_directory: Path,
    result: WeekResult,
    state: SimulationState,
    start_checksum: str,
    company_seed: int,
    provenance_run: ProvenanceRun,
) -> None:
    folder = weeks_directory(raw_data_directory) / result.week.label
    parameters = {
        "CompanySeed": company_seed,
        "Week": result.week.label,
        "StartStateSha256": start_checksum,
        "SimulationVersion": simulation_version(),
    }
    for name, table in result.tables.items():
        if table.empty:
            continue
        path = folder / f"{name}.csv"
        write_table(as_text_table(table), path)
        record_file_generation(
            provenance_run,
            generator=SIMULATION_NAME,
            file_path=path,
            row_count=len(table),
            generation_parameters=parameters,
            duration_seconds=0.0,
        )
    save_state(state, folder)
    logger.info(
        "Wrote week %s of the example company to %s (%s).",
        result.week.label,
        folder,
        ", ".join(f"{len(table)} {name}" for name, table in result.tables.items() if len(table)),
    )


# --- Assembling ------------------------------------------------------------------------------


def assemble_company_files(
    raw_data_directory: Path,
    prepared_data_directory: Path,
    company: dict[str, Any],
    provenance_run: ProvenanceRun,
    parameters: Parameters,
) -> Path:
    """Assemble every written week into the company's tables, in a new prepared folder."""
    started = time.perf_counter()
    folders = week_folders(raw_data_directory)
    weekly = [
        {path.stem: read_table(path) for path in sorted(folder.glob("*.csv"))}
        for folder in folders
    ]
    last_state = load_state(folders[-1] / STATE_FILE_NAME)
    drivers = _drivers(last_state)
    tables = assemble_company(
        weekly,
        drivers,
        str(parameters.simulation.first_day_of_data),
        str(parameters.simulation.ai_period_start),
        open_tasks(last_state),
    )
    directory = (
        prepared_data_directory / "synthetic" / datetime.now(UTC).strftime(ASSEMBLY_TIME_FORMAT)
    )
    writers = events_that_wrote_files(
        provenance_run.events_path, [path for folder in folders for path in folder.glob("*.csv")]
    )
    for name in COMPANY_TABLE_NAMES:
        path = directory / f"{name}.csv"
        write_table(tables[name], path)
        weekly_files = [
            folder / f"{name}.csv" for folder in folders if (folder / f"{name}.csv").is_file()
        ]
        provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source=str(weeks_directory(raw_data_directory))
            if weekly_files
            else "company reference data",
            destination=str(path),
            status="success",
            request_parameters={
                "Transformation": "weekly files assembled into the company's table"
                if weekly_files
                else "the company's reference data",
                "WeeksThrough": folders[-1].name,
                "WeeklyFiles": len(weekly_files),
            },
            row_count=len(tables[name]),
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            inputs=[
                event_id
                for weekly_file in weekly_files
                for event_id in writers.get(weekly_file, ())
            ],
        )
    summary = generation_summary(company, drivers, _use_case_savings(tables), folders[-1].name)
    (directory / GENERATION_SUMMARY_FILE_NAME).write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    logger.info(
        "Assembled %d weeks of the example company (%s to %s) from %s to %s: %s, in %.1f seconds.",
        len(folders),
        folders[0].name,
        folders[-1].name,
        weeks_directory(raw_data_directory),
        directory,
        ", ".join(f"{len(tables[name])} {name}" for name in COMPANY_TABLE_NAMES),
        time.perf_counter() - started,
    )
    return directory


def generation_summary(
    company: dict[str, Any],
    drivers: dict[str, UseCaseDrivers],
    savings: pd.DataFrame,
    weeks_through: str,
) -> dict[str, Any]:
    """The seed, each use case's drawn drivers, and its savings minus AI cost and verdict."""
    savings = savings.set_index("use_case_id")
    use_cases = {}
    for use_case in USE_CASES:
        drawn = asdict(drivers[use_case.use_case_id])
        mean_task_hours = float(
            sum(typical_hands_on_hours(task_type) for task_type in use_case.task_types)
            / len(use_case.task_types)
        )
        drawn["review_minutes_per_unit"] = (
            drawn["review_share_of_task_time"] * mean_task_hours * 60
        )
        use_cases[use_case.use_case_id] = {
            "drivers": {
                name: round(value, 4) if isinstance(value, float) else value
                for name, value in drawn.items()
                if name != "use_case_id"
            },
            "savings_minus_ai_cost_usd": round(
                float(savings.loc[use_case.use_case_id, "savings_minus_ai_cost_usd"]), 2
            ),
            "how_sure": savings.loc[use_case.use_case_id, "how_sure"],
            "verdict": savings.loc[use_case.use_case_id, "verdict"],
        }
    return {
        "label": company["label"],
        "seed": company["seed"],
        "seeds_tried": company["seeds_tried"],
        "seed_rule": seed_rule(company),
        "weeks_through": weeks_through,
        "improving_use_case": next(
            d.use_case_id for d in drivers.values() if d.trend == IMPROVING
        ),
        "declining_use_case": next(
            d.use_case_id for d in drivers.values() if d.trend == DECLINING
        ),
        "use_cases": use_cases,
    }


def _latest_assembly(prepared_data_directory: Path) -> Path | None:
    folders = sorted(
        path
        for path in (prepared_data_directory / "synthetic").glob("*T*Z")
        if (path / "tasks.csv").is_file()
    )
    return folders[-1] if folders else None


def latest_company_directory(prepared_data_directory: Path) -> Path:
    """The newest assembled company, for loading."""
    latest = _latest_assembly(prepared_data_directory)
    if latest is None:
        raise FileNotFoundError(
            f"No assembled example company in {prepared_data_directory / 'synthetic'}. "
            "Run `sunstone example advance` first."
        )
    return latest
