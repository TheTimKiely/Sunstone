"""What carries from one week to the next, saved as a JSON file with a checksum.

The state at the end of a week is everything the next week needs: the next ID to give each kind
of record, each source's momentum, and the records still in progress (open tickets, open deals,
customers and their renewal dates, rework not yet done). Saving it after every week lets any
week be simulated again from the state before it, and the checksum shows it was not changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

STATE_FILE_NAME = "state.json"


@dataclass
class SimulationState:
    """The simulation between two weeks. Values must be JSON-friendly: text, numbers, lists
    and dictionaries; times are stored as ISO 8601 text."""

    company_seed: int
    next_week_start: str  # the Monday the next week to simulate starts on, YYYY-MM-DD
    next_id: dict[str, int] = field(default_factory=dict)  # such as {"task": 7663}
    momentum: dict[str, float] = field(default_factory=dict)  # per source and division
    records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # in progress
    # Running totals per month and division, such as {"2026-05|DIV-ENG": {"regular_labor_usd":
    # 12000.0}}, for the month close and the budgets that compare with earlier months.
    monthly_totals: dict[str, dict[str, float]] = field(default_factory=dict)
    decisions: dict[str, Any] = field(default_factory=dict)  # made once, kept, such as a hire

    def add_to_month(self, month: str, division_id: str, measure: str, amount: float) -> None:
        totals = self.monthly_totals.setdefault(f"{month}|{division_id}", {})
        totals[measure] = totals.get(measure, 0.0) + amount

    def month_total(self, month: str, division_id: str, measure: str) -> float:
        return self.monthly_totals.get(f"{month}|{division_id}", {}).get(measure, 0.0)

    def take_id(self, kind: str) -> int:
        """The next number for this kind of record, counting up from 1."""
        number = self.next_id.get(kind, 1)
        self.next_id[kind] = number + 1
        return number

    def to_json(self) -> str:
        return json.dumps(
            {
                "company_seed": self.company_seed,
                "next_week_start": self.next_week_start,
                "next_id": self.next_id,
                "momentum": self.momentum,
                "records": self.records,
                "monthly_totals": self.monthly_totals,
                "decisions": self.decisions,
            },
            sort_keys=True,
            indent=1,
            ensure_ascii=False,
        )

    def checksum(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()


def save_state(state: SimulationState, directory: Path) -> Path:
    """Write state.json, with its checksum, into the week's folder. Returns the path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / STATE_FILE_NAME
    document = {"sha256": state.checksum(), "state": json.loads(state.to_json())}
    path.write_text(json.dumps(document, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    logger.debug("Saved the simulation state to %s (sha256 %s).", path, document["sha256"])
    return path


def load_state(path: Path) -> SimulationState:
    """Read a state.json written by save_state, refusing one whose checksum does not match."""
    document = json.loads(path.read_text(encoding="utf-8"))
    state = SimulationState(**document["state"])
    if state.checksum() != document["sha256"]:
        raise ValueError(
            f"{path} has been changed since it was saved: its checksum does not match its content"
        )
    return state
