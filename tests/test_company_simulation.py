"""Tests for the foundations of the weekly company simulation."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sunstone.company_simulation import ai_effects, value_driver_settings
from sunstone.company_simulation.calendar import (
    Week,
    add_working_time,
    calendar_factor,
    draw_moments,
    is_close_day,
    is_holiday,
    last_complete_week,
    weeks_between,
)
from sunstone.company_simulation.parameters import load_parameters
from sunstone.company_simulation.randomness import random_stream
from sunstone.company_simulation.state import SimulationState, load_state, save_state
from sunstone.company_simulation.volumes import draw_weekly_count, next_momentum
from sunstone.config import REPO_ROOT

PATTERNS = load_parameters().work_patterns
VOLUME = load_parameters().weekly_volume
THANKSGIVING_WEEK = Week(pd.Timestamp("2026-11-23"))  # Thursday 26 November is Thanksgiving
ORDINARY_WEEK = Week(pd.Timestamp("2026-11-16"))  # no holiday and no month-end close


# --- Parameters ------------------------------------------------------------------------------


def test_every_parameter_group_names_its_source_and_evidence() -> None:
    parameters = load_parameters()
    groups = [*parameters.work_patterns.values(), parameters.weekly_volume, parameters.simulation]
    assert all(group.source.strip() for group in groups)
    assert {group.evidence for group in groups} <= {"own data", "benchmark", "assumption"}


def test_a_pattern_with_the_wrong_number_of_hours_is_refused(tmp_path: Path) -> None:
    text = (REPO_ROOT / "src/sunstone/company_simulation/parameters.toml").read_text("utf-8")
    broken = tmp_path / "parameters.toml"
    broken.write_text(text.replace("0.15, 0.10, 0.08, 0.08,", "0.15,", 1), encoding="utf-8")

    with pytest.raises(ValueError, match="24 hour weights"):
        load_parameters.__wrapped__(broken)


# --- Calendar --------------------------------------------------------------------------------


def test_a_week_runs_monday_to_monday_and_has_an_iso_label() -> None:
    week = Week.containing(pd.Timestamp("2026-11-26 15:30"))

    assert week.start == pd.Timestamp("2026-11-23")
    assert week.end == pd.Timestamp("2026-11-30")
    assert week.label == "2026-W48"
    with pytest.raises(ValueError, match="Monday"):
        Week(pd.Timestamp("2026-11-24"))


def test_only_ended_weeks_count_as_complete() -> None:
    assert last_complete_week(pd.Timestamp("2026-11-24 09:00")).start == pd.Timestamp("2026-11-16")
    weeks = weeks_between(Week(pd.Timestamp("2026-11-02")), Week(pd.Timestamp("2026-11-16")))
    assert [week.label for week in weeks] == ["2026-W45", "2026-W46", "2026-W47"]


def test_holidays_and_close_days() -> None:
    assert is_holiday(pd.Timestamp("2026-11-26"))  # Thanksgiving
    assert is_holiday(pd.Timestamp("2026-12-25"))
    assert not is_holiday(pd.Timestamp("2026-11-27"))
    # November 2026's last two working days are the 27th and 30th; December's first three are
    # the 1st to the 3rd.
    assert is_close_day(pd.Timestamp("2026-11-30"))
    assert is_close_day(pd.Timestamp("2026-12-03"))
    assert not is_close_day(pd.Timestamp("2026-12-04"))


def test_a_holiday_week_has_less_office_work_and_support_still_has_some() -> None:
    engineering = calendar_factor(THANKSGIVING_WEEK, PATTERNS["engineering"])
    support = calendar_factor(THANKSGIVING_WEEK, PATTERNS["support"])

    # Engineering loses Thursday, about a fifth of its week, against the year's average week.
    assert engineering == pytest.approx(0.8, abs=0.05)
    assert engineering < support < 1.0


def test_the_calendar_moves_work_between_weeks_without_changing_the_year() -> None:
    first = Week.containing(pd.Timestamp("2026-01-05"))
    weeks = [week for week in weeks_between(first, Week(pd.Timestamp("2026-12-28")))]

    for pattern in PATTERNS.values():
        factors = [calendar_factor(week, pattern) for week in weeks]
        assert sum(factors) / len(factors) == pytest.approx(1.0), pattern.name


def test_finance_is_busier_in_a_week_with_month_end_close_days() -> None:
    close_week = Week(pd.Timestamp("2026-11-30"))  # 30 November to 4 December

    assert calendar_factor(close_week, PATTERNS["finance"]) > 1.0


def test_office_work_is_drawn_on_working_days_and_hours_only() -> None:
    rng = np.random.default_rng(1)
    moments = draw_moments(rng, THANKSGIVING_WEEK, PATTERNS["engineering"], 2_000)

    assert all(moment.weekday() < 5 for moment in moments)
    assert not any(moment.normalize() == pd.Timestamp("2026-11-26") for moment in moments)
    assert all(7 <= moment.hour <= 19 for moment in moments)


def test_support_tickets_follow_the_weekday_profile() -> None:
    rng = np.random.default_rng(2)
    moments = draw_moments(rng, ORDINARY_WEEK, PATTERNS["support"], 20_000)
    counts = pd.Series([moment.weekday() for moment in moments]).value_counts()

    assert counts[2] > counts[4] > counts[5]  # Wednesday > Friday > Saturday
    assert counts[5] + counts[6] > 0  # some weekend tickets


def test_waiting_time_stops_overnight_and_at_weekends() -> None:
    friday_afternoon = pd.Timestamp("2026-11-13 16:00")  # engineering works 08:00 to 19:00

    finished = add_working_time(friday_afternoon, 5.0, PATTERNS["engineering"])

    # 3 hours on Friday, then the weekend, then 2 hours from Monday 08:00.
    assert finished == pd.Timestamp("2026-11-16 10:00")


# --- Randomness, volumes, state --------------------------------------------------------------


def test_each_week_and_source_has_its_own_reproducible_stream() -> None:
    week = Week(pd.Timestamp("2026-11-09"))
    first = random_stream(20261122, week, "support").random(3)

    assert np.array_equal(first, random_stream(20261122, week, "support").random(3))
    assert not np.array_equal(first, random_stream(20261122, week, "sales").random(3))
    assert not np.array_equal(first, random_stream(20261122, week.next(), "support").random(3))


def test_weekly_counts_vary_more_than_poisson_around_the_expected_count() -> None:
    rng = np.random.default_rng(3)
    counts = np.array([draw_weekly_count(rng, 100.0, VOLUME) for _ in range(20_000)])

    assert counts.mean() == pytest.approx(100, rel=0.02)
    # Variance = mean + mean^2 / dispersion = 100 + 10,000 / 60, about 267.
    assert counts.var() == pytest.approx(100 + 100**2 / VOLUME.dispersion, rel=0.1)


def test_momentum_carries_over_from_week_to_week() -> None:
    rng = np.random.default_rng(4)
    momentum, series = 0.0, []
    for _ in range(5_000):
        momentum = next_momentum(rng, momentum, VOLUME)
        series.append(momentum)
    lag_one_correlation = np.corrcoef(series[:-1], series[1:])[0, 1]

    assert lag_one_correlation == pytest.approx(VOLUME.momentum_persistence, abs=0.05)


def test_state_is_saved_and_refused_when_changed(tmp_path: Path) -> None:
    state = SimulationState(company_seed=20261122, next_week_start="2026-11-02")
    assert state.take_id("task") == 1
    assert state.take_id("task") == 2
    state.records["open_deals"] = [{"deal_id": "DEAL-0001", "close_date": "2026-12-01"}]

    path = save_state(state, tmp_path)
    assert load_state(path) == state

    path.write_text(path.read_text("utf-8").replace("DEAL-0001", "DEAL-0002"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed since it was saved"):
        load_state(path)


# --- The AI effect model ---------------------------------------------------------------------


def _drivers(trend: str) -> ai_effects.UseCaseDrivers:
    return ai_effects.UseCaseDrivers(
        use_case_id="UC-SUPPORT-01",
        adoption_rate=0.8,
        usable_output_share=0.6,
        review_share_of_task_time=0.1,
        rework_rate_ratio=1.0,
        token_cost_share_of_labor_saved=0.5,
        realization_rate=0.5,
        replaceable_time_share=0.5,
        outcome_lift=0.0,
        catch_rate_lift=0.0,
        trend=trend,
    )


def test_trends_level_off_after_the_listed_months() -> None:
    improving = _drivers(ai_effects.IMPROVING)
    declining = _drivers(ai_effects.DECLINING)
    last = len(value_driver_settings.IMPROVING_ADOPTION_MULTIPLIERS) - 1

    assert improving.adoption_rate_in(0) < improving.adoption_rate_in(last)
    assert improving.adoption_rate_in(last + 6) == improving.adoption_rate_in(last)
    assert declining.rework_rate_ratio_in(last + 6) == declining.rework_rate_ratio_in(last)


def test_ai_replaces_part_of_the_work_and_adds_review_time() -> None:
    drivers = _drivers("")

    # 2 hours, of which 0.6 x 0.5 = 30% is replaced, plus 0.1 x 2 hours of review.
    assert ai_effects.hands_on_hours_with_ai(drivers, 2.0, 2.0) == pytest.approx(1.6)
    assert ai_effects.quality_score_mean(drivers, True, False) == pytest.approx(3.85)


def test_the_history_generator_still_makes_the_committed_company(tmp_path: Path) -> None:
    """Moving the effect model must not change one byte of the generated data."""
    sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
    import generate_synthetic_data as generator  # noqa: PLC0415 - needs its folder on the path

    tables, _ = generator.build_tables(20261122)
    for table_name, table in generator.format_for_csv(tables).items():
        generator.write_table_to_csv(table, table_name, tmp_path)
    fixture = REPO_ROOT / "tests" / "data" / "example_company"
    for written in sorted(tmp_path.glob("*.csv")):
        expected = (fixture / written.name).read_bytes().replace(b"\r\n", b"\n")
        assert written.read_bytes() == expected, written.name
