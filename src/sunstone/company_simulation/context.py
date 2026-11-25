"""What every part of a simulated week shares: the week, the state, the drivers, and the output.

Records are written in the week their event happens: a work item when it is completed, an AI
request when it is made, a missed defect when it is found. Something decided now that happens in
a later week (a ticket that will be closed next Tuesday, a deal that will close next month) is
held in the state's pending list and released in its own week. So a week's files hold exactly
what was created or changed that week, as a system's export of modified records would.

Rows are kept JSON-friendly, so the state can be saved between weeks: times are ISO text
("2026-11-16 09:30:00"), dates "2026-11-16", and missing values None.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation.ai_effects import UseCaseDrivers
from sunstone.company_simulation.calendar import Week
from sunstone.company_simulation.company import AI_PERIOD, BASELINE
from sunstone.company_simulation.parameters import Parameters, WorkPattern
from sunstone.company_simulation.randomness import random_stream
from sunstone.company_simulation.state import SimulationState

PENDING = "pending"  # the state's list of rows waiting for their week
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
DATE_FORMAT = "%Y-%m-%d"


def time_text(moment: pd.Timestamp | None) -> str | None:
    return (
        None if moment is None or pd.isna(moment) else pd.Timestamp(moment).strftime(TIME_FORMAT)
    )


def date_text(moment: pd.Timestamp | None) -> str | None:
    return (
        None if moment is None or pd.isna(moment) else pd.Timestamp(moment).strftime(DATE_FORMAT)
    )


def parse_time(text: str | None) -> pd.Timestamp | None:
    return None if text is None else pd.Timestamp(text)


@dataclass
class WeekContext:
    """One week being simulated."""

    week: Week
    state: SimulationState
    drivers: dict[str, UseCaseDrivers]
    parameters: Parameters
    rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # written this week
    _streams: dict[str, np.random.Generator] = field(default_factory=dict)

    @property
    def ai_period_start(self) -> pd.Timestamp:
        return pd.Timestamp(self.parameters.simulation.ai_period_start)

    def rng(self, source_name: str) -> np.random.Generator:
        """The week's random stream for one source system (see randomness.py)."""
        if source_name not in self._streams:
            self._streams[source_name] = random_stream(
                self.state.company_seed, self.week, source_name
            )
        return self._streams[source_name]

    def pattern(self, name: str) -> WorkPattern:
        return self.parameters.work_patterns[name]

    def measurement_period(self, moment: pd.Timestamp) -> str:
        """baseline before AI was introduced, ai_period from then on."""
        return BASELINE if pd.Timestamp(moment) < self.ai_period_start else AI_PERIOD

    def ai_month_number(self, moment: pd.Timestamp) -> int:
        """0 for the first AI month, 1 for the next, and so on."""
        moment, start = pd.Timestamp(moment), self.ai_period_start
        return (moment.year - start.year) * 12 + moment.month - start.month

    def write_when(self, table: str, moment: pd.Timestamp, row: dict[str, Any]) -> None:
        """Write the row this week if its moment falls in the week; otherwise hold it until the
        week it does."""
        if pd.Timestamp(moment) < self.week.end:
            self.rows.setdefault(table, []).append(row)
        else:
            self.state.records.setdefault(PENDING, []).append(
                {"table": table, "due": time_text(moment), "row": row}
            )

    def release_pending(self) -> None:
        """Write the held rows whose moment falls in this week."""
        still_pending = []
        for item in self.state.records.get(PENDING, []):
            if pd.Timestamp(item["due"]) < self.week.end:
                self.rows.setdefault(item["table"], []).append(item["row"])
            else:
                still_pending.append(item)
        self.state.records[PENDING] = still_pending
