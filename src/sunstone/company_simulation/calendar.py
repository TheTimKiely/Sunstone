"""The example company's calendar: weeks, working days, holidays, and when things happen.

All times are UTC without a zone, as the company's files write them. A week runs from
Monday 00:00 up to, not including, the next Monday 00:00, like a FOCUS charge period.

Real work is not spread evenly over the week. Each kind of work has a pattern (see
parameters.toml): weights for the days of the week and the hours of the day, how much a
public holiday quietens it, and how much busier the month-end close makes it. Holidays are the
US federal holidays, as pandas lists them.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

from sunstone.company_simulation.parameters import WorkPattern

DAYS_PER_WEEK = 7
# The month-end close: this many working days at the end of a month, and at the start of the
# next, count as close days.
CLOSE_DAYS_AT_MONTH_END = 2
CLOSE_DAYS_AT_MONTH_START = 3


@dataclass(frozen=True)
class Week:
    """One week: Monday 00:00 up to, not including, the next Monday 00:00."""

    start: pd.Timestamp

    def __post_init__(self) -> None:
        if self.start != self.start.normalize() or self.start.weekday() != 0:
            raise ValueError(f"A week starts on a Monday at 00:00, not at {self.start}")

    @classmethod
    def containing(cls, moment: pd.Timestamp) -> Week:
        day = pd.Timestamp(moment).normalize()
        return cls(day - pd.Timedelta(days=day.weekday()))

    @property
    def end(self) -> pd.Timestamp:
        return self.start + pd.Timedelta(days=DAYS_PER_WEEK)

    @property
    def days(self) -> list[pd.Timestamp]:
        return [self.start + pd.Timedelta(days=number) for number in range(DAYS_PER_WEEK)]

    @property
    def label(self) -> str:
        """The ISO week, such as 2026-W46."""
        iso = self.start.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    def next(self) -> Week:
        return Week(self.end)

    def previous(self) -> Week:
        return Week(self.start - pd.Timedelta(days=DAYS_PER_WEEK))


def weeks_between(first: Week, last: Week) -> list[Week]:
    """Every week from first to last, both included."""
    weeks, week = [], first
    while week.start <= last.start:
        weeks.append(week)
        week = week.next()
    return weeks


def last_complete_week(now: pd.Timestamp) -> Week:
    """The latest week that has ended by now: a week is generated only once it is over."""
    return Week.containing(now).previous()


@cache
def _holidays_in_year(year: int) -> frozenset[pd.Timestamp]:
    holidays = USFederalHolidayCalendar().holidays(
        start=pd.Timestamp(year=year, month=1, day=1),
        end=pd.Timestamp(year=year, month=12, day=31),
    )
    return frozenset(pd.Timestamp(day) for day in holidays)


def is_holiday(day: pd.Timestamp) -> bool:
    day = pd.Timestamp(day).normalize()
    return day in _holidays_in_year(day.year)


def is_working_day(day: pd.Timestamp) -> bool:
    """Monday to Friday, and not a holiday."""
    day = pd.Timestamp(day).normalize()
    return day.weekday() < 5 and not is_holiday(day)


@cache
def _working_days_in_month(year: int, month: int) -> tuple[pd.Timestamp, ...]:
    first = pd.Timestamp(year=year, month=month, day=1)
    days = pd.date_range(first, first + pd.offsets.MonthEnd(0), freq="D")
    return tuple(day for day in days if is_working_day(day))


def is_close_day(day: pd.Timestamp) -> bool:
    """A month-end close day: one of the last two or first three working days of a month."""
    day = pd.Timestamp(day).normalize()
    working_days = _working_days_in_month(day.year, day.month)
    return (
        day in working_days[-CLOSE_DAYS_AT_MONTH_END:]
        or day in working_days[:CLOSE_DAYS_AT_MONTH_START]
    )


def day_weight(day: pd.Timestamp, pattern: WorkPattern) -> float:
    """How much of a week's work of this kind falls on this day, before normalizing."""
    weight = pattern.day_of_week_weights[pd.Timestamp(day).weekday()]
    if is_holiday(day):
        weight *= pattern.holiday_factor
    if pattern.month_end_factor != 1.0 and is_close_day(day):
        weight *= pattern.month_end_factor
    return weight


def calendar_factor(week: Week, pattern: WorkPattern) -> float:
    """This week's volume relative to an average week of the year: below 1 with a holiday,
    above 1 with a month-end close for work that peaks then.

    Measuring against the year's average week, not an ordinary week, moves work between weeks
    without changing the year's total: the monthly rates in company.py stay the averages.
    """
    week_weight = sum(day_weight(day, pattern) for day in week.days)
    return week_weight / _average_week_weight(pattern, week.start.year)


@cache
def _average_week_weight(pattern: WorkPattern, year: int) -> float:
    """The average weight of the weeks that start in the year."""
    first = Week.containing(pd.Timestamp(year=year, month=1, day=1))
    if first.start.year < year:
        first = first.next()
    weeks = []
    while first.start.year == year:
        weeks.append(sum(day_weight(day, pattern) for day in first.days))
        first = first.next()
    return sum(weeks) / len(weeks)


def draw_moments(
    rng: np.random.Generator, week: Week, pattern: WorkPattern, count: int
) -> list[pd.Timestamp]:
    """When count events of this kind happen in the week: a day by the day weights, an hour by
    the hour weights, and a minute at random. Returned in the order drawn."""
    if count == 0:
        return []
    day_weights = np.array([day_weight(day, pattern) for day in week.days])
    if day_weights.sum() == 0:
        raise ValueError(f"No {pattern.name} work can happen in week {week.label}")
    hour_weights = np.array(pattern.hour_of_day_weights)
    day_numbers = rng.choice(DAYS_PER_WEEK, size=count, p=day_weights / day_weights.sum())
    hours = rng.choice(len(hour_weights), size=count, p=hour_weights / hour_weights.sum())
    minutes = rng.integers(0, 60, size=count)
    return [
        week.start + pd.Timedelta(days=int(day), hours=int(hour), minutes=int(minute))
        for day, hour, minute in zip(day_numbers, hours, minutes, strict=True)
    ]


def add_working_time(start: pd.Timestamp, hours: float, pattern: WorkPattern) -> pd.Timestamp:
    """The moment that many working hours after start, counting only this kind of work's
    working hours: waiting stops overnight, and at weekends and holidays for work that pauses
    then. This is how real cycle times stretch over nights and weekends."""
    remaining = pd.Timedelta(hours=hours)
    moment = pd.Timestamp(start)
    start_hour, end_hour = pattern.working_hours
    while True:
        day = moment.normalize()
        opens, closes = day + pd.Timedelta(hours=start_hour), day + pd.Timedelta(hours=end_hour)
        is_open_day = pattern.works_weekends or is_working_day(day)
        if is_open_day and moment < closes:
            moment = max(moment, opens)
            available = closes - moment
            if remaining <= available:
                return moment + remaining
            remaining -= available
        moment = day + pd.Timedelta(days=1)


def draw_moment_between(
    rng: np.random.Generator, first_day: pd.Timestamp, last_day: pd.Timestamp, pattern: WorkPattern
) -> pd.Timestamp:
    """One moment of this kind of work from first_day to last_day, both included: a day by the
    day weights, an hour by the hour weights. If no day in the range has any weight (a weekend,
    say), the next day that has some."""
    days = list(
        pd.date_range(pd.Timestamp(first_day).normalize(), pd.Timestamp(last_day).normalize())
    )
    weights = np.array([day_weight(day, pattern) for day in days])
    while weights.sum() == 0:
        days = [days[-1] + pd.Timedelta(days=1)]
        weights = np.array([day_weight(days[0], pattern)])
    day = days[int(rng.choice(len(days), p=weights / weights.sum()))]
    hour_weights = np.array(pattern.hour_of_day_weights)
    hour = int(rng.choice(len(hour_weights), p=hour_weights / hour_weights.sum()))
    return day + pd.Timedelta(hours=hour, minutes=int(rng.integers(0, 60)))
