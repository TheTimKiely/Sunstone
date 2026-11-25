"""The simulation's parameters, read from parameters.toml and checked.

Every parameter group carries its source and the strength of its evidence (own data,
benchmark, or assumption), so a reader can tell a measured pattern from a guess.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path

PARAMETERS_PATH = Path(__file__).resolve().parent / "parameters.toml"
EVIDENCE_LEVELS = ("own data", "benchmark", "assumption")
DAYS_PER_WEEK = 7
HOURS_PER_DAY = 24


@dataclass(frozen=True)
class WorkPattern:
    """When one kind of work happens: days of the week, hours of the day, holidays, month end."""

    name: str
    description: str
    day_of_week_weights: tuple[float, ...]  # Monday to Sunday
    hour_of_day_weights: tuple[float, ...]  # 00 to 23, UTC
    holiday_factor: float  # a holiday's weight relative to the same weekday without one
    month_end_factor: float  # a month-end close day's weight relative to another day
    works_weekends: bool  # whether waiting time counts at weekends
    working_hours: tuple[int, int]  # the hours waiting time counts in: start included, end not
    source: str
    evidence: str


@dataclass(frozen=True)
class WeeklyVolume:
    """How a weekly count moves from week to week (see volumes.py)."""

    momentum_persistence: float
    momentum_spread: float
    dispersion: float
    source: str
    evidence: str


@dataclass(frozen=True)
class SimulationSettings:
    warm_up_weeks: int
    first_day_of_data: date
    ai_period_start: date
    source: str
    evidence: str


@dataclass(frozen=True)
class AiUsageTail:
    """How heavy-tailed tokens per request are (see ai_usage.py)."""

    token_spread: float  # sigma of the lognormal draw
    long_context_share: float  # share of requests that are long-context
    long_context_multiplier: float  # how many times longer such a request is
    source: str
    evidence: str


@dataclass(frozen=True)
class QuarterEndSales:
    """How deals bunch at quarter end (see sales.py)."""

    pull_share: float  # share of early-next-quarter deals pulled into this quarter
    pull_window_days: int  # how early in the next quarter a deal can be pulled from
    extra_discount_percent: float  # extra discount on deals closing in that window before
    source: str
    evidence: str


@dataclass(frozen=True)
class CloudBill:
    """How daily cloud cost moves with the working week (see bill.py)."""

    weekend_factor_by_service_category: dict[str, float]
    source: str
    evidence: str


@dataclass(frozen=True)
class Parameters:
    work_patterns: dict[str, WorkPattern]
    weekly_volume: WeeklyVolume
    simulation: SimulationSettings
    ai_usage: AiUsageTail
    sales: QuarterEndSales
    cloud_bill: CloudBill


@cache
def load_parameters(path: Path = PARAMETERS_PATH) -> Parameters:
    """Read and check the parameters file. Raises ValueError naming the file and the group."""
    with path.open("rb") as parameters_file:
        content = tomllib.load(parameters_file)

    work_patterns = {}
    for name, pattern in content["work_patterns"].items():
        _check_evidence(path, f"work_patterns.{name}", pattern)
        days = tuple(float(weight) for weight in pattern["day_of_week_weights"])
        hours = tuple(float(weight) for weight in pattern["hour_of_day_weights"])
        if len(days) != DAYS_PER_WEEK or len(hours) != HOURS_PER_DAY:
            raise ValueError(
                f"{path}: work_patterns.{name} needs {DAYS_PER_WEEK} day weights and "
                f"{HOURS_PER_DAY} hour weights, not {len(days)} and {len(hours)}"
            )
        if min(days + hours) < 0 or sum(days) == 0 or sum(hours) == 0:
            raise ValueError(f"{path}: work_patterns.{name} weights must be >= 0, some above 0")
        start_hour, end_hour = pattern["working_hours"]
        if not 0 <= start_hour < end_hour <= HOURS_PER_DAY:
            raise ValueError(f"{path}: work_patterns.{name} working_hours must be within a day")
        work_patterns[name] = WorkPattern(
            name=name,
            description=pattern["description"],
            day_of_week_weights=days,
            hour_of_day_weights=hours,
            holiday_factor=float(pattern["holiday_factor"]),
            month_end_factor=float(pattern["month_end_factor"]),
            works_weekends=bool(pattern["works_weekends"]),
            working_hours=(int(start_hour), int(end_hour)),
            source=pattern["source"],
            evidence=pattern["evidence"],
        )

    volume = content["weekly_volume"]
    _check_evidence(path, "weekly_volume", volume)
    simulation = content["simulation"]
    _check_evidence(path, "simulation", simulation)
    ai_usage = content["ai_usage"]
    _check_evidence(path, "ai_usage", ai_usage)
    sales = content["sales"]
    _check_evidence(path, "sales", sales)
    cloud_bill = content["cloud_bill"]
    _check_evidence(path, "cloud_bill", cloud_bill)
    return Parameters(
        work_patterns=work_patterns,
        weekly_volume=WeeklyVolume(
            momentum_persistence=float(volume["momentum_persistence"]),
            momentum_spread=float(volume["momentum_spread"]),
            dispersion=float(volume["dispersion"]),
            source=volume["source"],
            evidence=volume["evidence"],
        ),
        simulation=SimulationSettings(
            warm_up_weeks=int(simulation["warm_up_weeks"]),
            first_day_of_data=simulation["first_day_of_data"],
            ai_period_start=simulation["ai_period_start"],
            source=simulation["source"],
            evidence=simulation["evidence"],
        ),
        ai_usage=AiUsageTail(
            token_spread=float(ai_usage["token_spread"]),
            long_context_share=float(ai_usage["long_context_share"]),
            long_context_multiplier=float(ai_usage["long_context_multiplier"]),
            source=ai_usage["source"],
            evidence=ai_usage["evidence"],
        ),
        sales=QuarterEndSales(
            pull_share=float(sales["quarter_end_pull_share"]),
            pull_window_days=int(sales["quarter_end_pull_window_days"]),
            extra_discount_percent=float(sales["quarter_end_extra_discount_percent"]),
            source=sales["source"],
            evidence=sales["evidence"],
        ),
        cloud_bill=CloudBill(
            weekend_factor_by_service_category={
                category: float(factor)
                for category, factor in cloud_bill["weekend_factor_by_service_category"].items()
            },
            source=cloud_bill["source"],
            evidence=cloud_bill["evidence"],
        ),
    )


def _check_evidence(path: Path, group: str, values: dict) -> None:
    if not str(values.get("source", "")).strip():
        raise ValueError(f"{path}: {group} needs a source")
    if values.get("evidence") not in EVIDENCE_LEVELS:
        raise ValueError(
            f"{path}: {group} evidence must be one of {', '.join(EVIDENCE_LEVELS)}, "
            f"not {values.get('evidence')!r}"
        )
