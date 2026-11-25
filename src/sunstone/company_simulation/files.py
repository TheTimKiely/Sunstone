"""The simulation's files: one folder per week, and how tables are written as CSV text.

    data/raw/synthetic/
        company.json                 the company seed, and how it was chosen
        weeks/2026-W46/tasks.csv     what was created or changed that week, per table
        weeks/2026-W46/state.json    the state at the end of the week, with its checksum

The same text formats are used for week files and for the assembled tables, and they are the
formats the company's files have always had: times "2026-11-16 09:30:00", dates "2026-11-16",
FOCUS charge times "2026-11-16T00:00:00Z", booleans True and False, missing values empty.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

WEEKS_FOLDER = "weeks"
COMPANY_FILE_NAME = "company.json"
FOCUS_TIME_COLUMNS = ("ChargePeriodStart", "ChargePeriodEnd", "BillingPeriodStart")
WHOLE_NUMBER_COLUMNS = ("quality_score", "ai_request_count")  # may be missing, never fractional


def synthetic_directory(raw_data_directory: Path) -> Path:
    return raw_data_directory / "synthetic"


def weeks_directory(raw_data_directory: Path) -> Path:
    return synthetic_directory(raw_data_directory) / WEEKS_FOLDER


def week_folders(raw_data_directory: Path) -> list[Path]:
    """Every week folder, oldest first (ISO week labels sort in time order)."""
    directory = weeks_directory(raw_data_directory)
    return sorted(path for path in directory.glob("*-W*") if path.is_dir())


def as_text_table(table: pd.DataFrame) -> pd.DataFrame:
    """A table as the text its CSV file holds."""
    table = table.copy()
    for column in FOCUS_TIME_COLUMNS:
        if column in table:
            table[column] = pd.to_datetime(table[column]).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    for column in WHOLE_NUMBER_COLUMNS:
        if column in table:
            table[column] = table[column].astype("Int64")
    return table.astype(object).where(table.notna(), "").astype(str)


def write_table(table: pd.DataFrame, path: Path) -> None:
    """Write a text table with Unix line endings, so the same data gives the same bytes on
    every operating system."""
    path.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(path, index=False, lineterminator="\n")


def read_table(path: Path) -> pd.DataFrame:
    """A CSV file as text, exactly as written: no value is reinterpreted."""
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def read_company(raw_data_directory: Path) -> dict[str, Any] | None:
    path = synthetic_directory(raw_data_directory) / COMPANY_FILE_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_company(raw_data_directory: Path, company: dict[str, Any]) -> Path:
    path = synthetic_directory(raw_data_directory) / COMPANY_FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(company, indent=2) + "\n", encoding="utf-8")
    return path
