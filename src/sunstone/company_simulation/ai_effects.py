"""How AI changes the company's work: the value model, defined once.

Each use case's AI effect comes from value drivers drawn at random from the ranges in
value_driver_settings.py (no use case is assigned a value level). This module holds those
drivers and the rules that turn them into effects on a task, a deal or a renewal. Both the
history generator and the weekly simulation use it, so the rules cannot drift apart.

The functions that change a task are pure: they take numbers already drawn and return numbers,
so the caller decides the order of its random draws.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.company import (
    AI_USAGE_BY_DIVISION,
    MICRO_USD_PER_USD,
    average_loaded_hourly_rate,
    expected_cost_per_request_micro_usd,
    typical_hands_on_hours,
)
from sunstone.company_simulation.use_cases import USE_CASES

AI_SUPPORTED = "ai_supported"
IMPROVING = "improving"  # the use case whose adoption grows month by month
DECLINING = "declining"  # the use case whose rework gets worse month by month
# Waiting time AI removes, as a share of the usable output share: usable AI output means less
# back-and-forth before the work is done.
WAITING_REDUCTION_PER_USABLE_OUTPUT = 0.3
QUALITY_SCORE_WITHOUT_AI = 3.9
# Usable output share at which AI neither raises nor lowers the quality score.
QUALITY_NEUTRAL_USABLE_OUTPUT_SHARE = 0.65
QUALITY_SCORE_DROP_WITH_REWORK = 0.6
MAXIMUM_REWORK_RATE = 0.9
MINIMUM_HANDS_ON_HOURS = 0.05
WIN_PROBABILITY_LIMITS = (0.02, 0.95)
RENEWAL_RATE_LIMITS = (0.05, 0.99)


@dataclass(frozen=True)
class UseCaseDrivers:
    """The randomly drawn value drivers of one use case. Ranges are in value_driver_settings.py."""

    use_case_id: str
    adoption_rate: float
    usable_output_share: float
    review_share_of_task_time: float
    rework_rate_ratio: float
    token_cost_share_of_labor_saved: float
    realization_rate: float
    replaceable_time_share: float
    outcome_lift: float  # change in renewal or win probability with AI; 0 without an outcome
    catch_rate_lift: float  # change in defects or payment errors caught with AI; 0 otherwise
    trend: str  # IMPROVING, DECLINING or ""

    def adoption_rate_in(self, ai_month_number: int) -> float:
        """Adoption in the given AI month (0 is the first). The improving use case ramps up
        over the first months, then stays at its full rate."""
        if self.trend == IMPROVING:
            return self.adoption_rate * _trend_multiplier(
                settings.IMPROVING_ADOPTION_MULTIPLIERS, ai_month_number
            )
        return self.adoption_rate

    def rework_rate_ratio_in(self, ai_month_number: int) -> float:
        """The rework ratio in the given AI month. The declining use case's rework gets worse
        over the first months, then stays at its worst."""
        if self.trend == DECLINING:
            return self.rework_rate_ratio * _trend_multiplier(
                settings.DECLINING_REWORK_MULTIPLIERS, ai_month_number
            )
        return self.rework_rate_ratio


def _trend_multiplier(multipliers: tuple[float, ...], ai_month_number: int) -> float:
    """The month's multiplier; months after the listed ones keep the last value."""
    return multipliers[min(ai_month_number, len(multipliers) - 1)]


def draw_value_drivers(rng: np.random.Generator) -> dict[str, UseCaseDrivers]:
    """Draw every use case's drivers, and pick one use case that improves and one that declines."""
    use_case_ids = [use_case.use_case_id for use_case in USE_CASES]
    improving, declining = rng.choice(use_case_ids, size=2, replace=False)
    drivers = {}
    for use_case in USE_CASES:
        drawn = {}
        for name, (low, high) in settings.DRIVER_RANGES.items():
            if name in settings.LOG_SCALE_DRIVERS:
                drawn[name] = float(np.exp(rng.uniform(np.log(low), np.log(high))))
            else:
                drawn[name] = float(rng.uniform(low, high))
        outcome_lift = (
            float(rng.uniform(*settings.OUTCOME_LIFT_RANGE)) if use_case.outcome_metric else 0.0
        )
        catch_rate_lift = 0.0
        if use_case.use_case_id == "UC-ENG-02":
            catch_rate_lift = float(rng.uniform(*settings.DEFECT_CATCH_RATE_LIFT_RANGE))
        elif use_case.use_case_id == "UC-FIN-01":
            catch_rate_lift = float(rng.uniform(*settings.PAYMENT_ERROR_CATCH_RATE_LIFT_RANGE))
        trend = {improving: IMPROVING, declining: DECLINING}.get(use_case.use_case_id, "")
        drivers[use_case.use_case_id] = UseCaseDrivers(
            use_case.use_case_id,
            **drawn,
            outcome_lift=outcome_lift,
            catch_rate_lift=catch_rate_lift,
            trend=trend,
        )
    return drivers


# --- A task ----------------------------------------------------------------------------------


def rework_rate(drivers: UseCaseDrivers, ai_was_used: bool, ai_month_number: int) -> float:
    """The chance the task needs rework: the use case's rate without AI, times its rework
    ratio when AI was used, capped."""
    rate = settings.REWORK_RATE_WITHOUT_AI[drivers.use_case_id]
    if ai_was_used:
        rate *= drivers.rework_rate_ratio_in(ai_month_number)
    return min(rate, MAXIMUM_REWORK_RATE)


def hands_on_hours_with_ai(
    drivers: UseCaseDrivers, hours_without_ai: float, task_size_hours: float
) -> float:
    """Hands-on hours when AI was used: usable output replaces part of the work, and checking
    the output adds review time."""
    replaced_share = drivers.usable_output_share * drivers.replaceable_time_share
    review_hours = drivers.review_share_of_task_time * task_size_hours
    return hours_without_ai * (1 - replaced_share) + review_hours


def waiting_hours_with_ai(drivers: UseCaseDrivers, waiting_hours: float) -> float:
    return waiting_hours * (1 - WAITING_REDUCTION_PER_USABLE_OUTPUT * drivers.usable_output_share)


def quality_score_mean(drivers: UseCaseDrivers, ai_was_used: bool, needed_rework: bool) -> float:
    """The mean of the 1-5 quality score: AI moves it with its usable output share; rework
    lowers it."""
    mean = QUALITY_SCORE_WITHOUT_AI + (
        drivers.usable_output_share - QUALITY_NEUTRAL_USABLE_OUTPUT_SHARE if ai_was_used else 0.0
    )
    if needed_rework:
        mean -= QUALITY_SCORE_DROP_WITH_REWORK
    return mean


# --- Deals and renewals ----------------------------------------------------------------------


def won_probability(
    lead_group: str, proposal_group: str, follow_up_group: str, drivers: dict[str, UseCaseDrivers]
) -> float:
    """The base win rate plus the lift of each "deal won" use case whose AI was on for the deal."""
    probability = settings.WIN_RATE_WITHOUT_AI
    for group, use_case_id in [
        (lead_group, "UC-MKT-02"),
        (proposal_group, "UC-SALES-01"),
        (follow_up_group, "UC-SALES-02"),
    ]:
        if group == AI_SUPPORTED:
            probability += drivers[use_case_id].outcome_lift
    return float(np.clip(probability, *WIN_PROBABILITY_LIMITS))


def renewal_rate_with_support_ai(drivers: dict[str, UseCaseDrivers]) -> float:
    """Both Support use cases act on the same customers, so their renewal lifts add up."""
    lift = drivers["UC-SUPPORT-01"].outcome_lift + drivers["UC-SUPPORT-02"].outcome_lift
    return float(np.clip(settings.RENEWAL_RATE_WITHOUT_AI + lift, *RENEWAL_RATE_LIMITS))


# --- AI usage cost ---------------------------------------------------------------------------


def token_scale(task_type: str, division_id: str, drivers: UseCaseDrivers) -> float:
    """Scales token counts so AI usage cost per unit is the drawn share of the labor AI saves.

    Expected labor saved per unit is the task's size times the hourly rate times the replaced
    share less the review share. It is floored at 5% of the task's labor, so a use case whose AI
    saves nothing still has a token bill.
    """
    task_labor_usd = typical_hands_on_hours(task_type) * average_loaded_hourly_rate(division_id)
    saved_share = (
        drivers.usable_output_share * drivers.replaceable_time_share
        - drivers.review_share_of_task_time
    )
    labor_saved_usd = task_labor_usd * max(saved_share, 0.05)
    target_usage_cost_usd = drivers.token_cost_share_of_labor_saved * labor_saved_usd
    requests_per_unit = settings.USABLE_REQUESTS_PER_TASK / drivers.usable_output_share
    target_per_request_micro_usd = target_usage_cost_usd * MICRO_USD_PER_USD / requests_per_unit
    return target_per_request_micro_usd / expected_cost_per_request_micro_usd(
        AI_USAGE_BY_DIVISION[division_id]
    )
