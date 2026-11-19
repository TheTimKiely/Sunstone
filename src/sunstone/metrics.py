from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

ZERO = Decimal("0")


def _d(value: Decimal | int | float | str) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def total_cost(costs: Iterable[Decimal | int | float | str]) -> Decimal:
    """Sum effective costs. Negative credits/refunds are intentionally preserved."""
    return sum((_d(value) for value in costs), start=ZERO)


def cost_per_successful_outcome(
    total_cost_amount: Decimal | int | float | str,
    successful_outcomes: int,
) -> Decimal | None:
    """All consumed cost stays in the numerator, including failed attempts."""
    if successful_outcomes <= 0:
        return None
    return _d(total_cost_amount) / Decimal(successful_outcomes)


def capacity_hours_released(
    baseline_minutes_per_task: Decimal | int | float | str,
    assisted_minutes_per_task: Decimal | int | float | str,
    task_volume: int = 1,
) -> Decimal:
    """Operational capacity released; this is not cash savings."""
    if task_volume < 0:
        raise ValueError("task_volume cannot be negative")
    delta_minutes = _d(baseline_minutes_per_task) - _d(assisted_minutes_per_task)
    return (delta_minutes * Decimal(task_volume)) / Decimal(60)


def capacity_value(
    capacity_hours: Decimal | int | float | str,
    loaded_hourly_rate: Decimal | int | float | str,
) -> Decimal:
    """Economic capacity value, normally CALCULATED/BENCHMARK rather than FINANCIAL."""
    return _d(capacity_hours) * _d(loaded_hourly_rate)


def roi(
    realized_value: Decimal | int | float | str,
    total_cost_amount: Decimal | int | float | str,
) -> Decimal | None:
    """ROI based on realized value. Modeled scenarios should be labeled MODELED upstream."""
    cost = _d(total_cost_amount)
    if cost == 0:
        return None
    return (_d(realized_value) - cost) / cost


def expected_loss(
    probability: Decimal | int | float | str,
    impact: Decimal | int | float | str,
) -> Decimal:
    p = _d(probability)
    if p < 0 or p > 1:
        raise ValueError("probability must be between 0 and 1")
    return p * _d(impact)


def risk_adjusted_net_value(
    realized_value: Decimal | int | float | str,
    total_cost_amount: Decimal | int | float | str,
    expected_loss_avoided: Decimal | int | float | str = ZERO,
    expected_incremental_loss: Decimal | int | float | str = ZERO,
) -> Decimal:
    """Economic arithmetic only; risk-appetite/prohibited-risk gates remain separate."""
    return (
        _d(realized_value)
        + _d(expected_loss_avoided)
        - _d(total_cost_amount)
        - _d(expected_incremental_loss)
    )
