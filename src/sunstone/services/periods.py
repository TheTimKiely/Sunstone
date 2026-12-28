"""Natural periods: "last month", "Q3", "October", "since launch" and the like, as dates.

A period is start-inclusive and end-exclusive, like FOCUS charge periods, and its days are the
UTC days charges are billed for. "Today", which "last month" and the like are counted from, is
the local date (sunstone.local_time). Quarters are calendar quarters. A month or quarter named
without a year is the most recent one that has started. "Since launch" means since the AI
period started, which the caller reads from the data.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from datetime import date, timedelta

from sunstone.metric_core.results import Period
from sunstone.services.input_errors import InputNotUnderstoodError

PERIOD_EXAMPLES = (
    "'last month', '2026-10', 'October 2026', 'Q3 2026', 'last 3 months', 'this year', "
    "'since launch', or '2026-09-01 to 2026-09-30'"
)
MONTH_NUMBERS = {
    name.lower(): number
    for names in (calendar.month_name, calendar.month_abbr)
    for number, name in enumerate(names)
    if name
} | {"sept": 9}
SINCE_LAUNCH_PHRASES = {
    "since launch",
    "since the launch",
    "since ai launched",
    "since ai launch",
    "since ai started",
    "since we started using ai",
    "since ai",
    "ai period",
    "the ai period",
    "since rollout",
}
_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "nine": 9,
    "twelve": 12,
}
_LAST_N = re.compile(
    r"^(?:last|past|previous|the last|the past)\s+(\w+)\s+(?:full\s+)?(day|month)s?$"
)
_YEAR = re.compile(r"^(\d{4})$")
_MONTH = re.compile(r"^(\d{4})-(\d{1,2})$")
_DAY = r"(\d{4}-\d{2}-\d{2})"
_DAY_RANGE = re.compile(rf"^(?:from\s+)?{_DAY}\s*(?:to|until|through|-)\s*{_DAY}$")
_MONTH_RANGE = re.compile(
    r"^(?:from\s+)?(\d{4}-\d{1,2})\s*(?:to|until|through|-)\s*(\d{4}-\d{1,2})$"
)
_NAMED_MONTH = re.compile(r"^([a-z]+)\.?(?:\s+(\d{4}))?$")
_QUARTER = re.compile(r"^(?:q([1-4])(?:\s+|-)?(\d{4})?|(\d{4})(?:\s+|-)?q([1-4]))$")


def month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def add_months(day: date, months: int) -> date:
    """The first day of the month that many months after day's month."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def period_label(start: date, end: date) -> str:
    """A period in words: "November 2026", "June to November 2026", or "2026-09-01 to
    2026-09-30" (the last day shown is the last day covered)."""
    if start.day == 1 and end.day == 1:
        last_month = add_months(end, -1)
        if start == last_month:
            return f"{start:%B %Y}"
        if start.year == last_month.year:
            return f"{start:%B} to {last_month:%B %Y}"
        return f"{start:%B %Y} to {last_month:%B %Y}"
    last_day = end - timedelta(days=1)
    if start == last_day:
        return f"{start:%d %B %Y}".lstrip("0")
    return f"{start.isoformat()} to {last_day.isoformat()}"


def make_period(start: date, end: date, label: str | None = None) -> Period:
    if end <= start:
        raise InputNotUnderstoodError(
            f"The period {start.isoformat()} to {end.isoformat()} ends before it starts. "
            f"Try one of: {PERIOD_EXAMPLES}."
        )
    return Period(start=start, end=end, label=label or period_label(start, end))


def last_full_month(today: date) -> Period:
    """The last calendar month that has ended."""
    this_month = today.replace(day=1)
    return make_period(add_months(this_month, -1), this_month)


def last_full_months(today: date, months: int) -> Period:
    """The last `months` calendar months that have ended."""
    this_month = today.replace(day=1)
    return make_period(add_months(this_month, -months), this_month)


def resolve_period(
    text: str | None,
    *,
    default: Period,
    today: date,
    ai_period_start: Callable[[], date] | None = None,
) -> Period:
    """The period a user's words mean. Empty means the default.

    ai_period_start gives the first day of the AI period, for "since launch"; it is called only
    when the words need it, because reading it can be slow. Raises InputNotUnderstoodError, with
    examples, for words it cannot read.
    """
    if text is None or not text.strip():
        return default
    words = " ".join(text.lower().replace(",", " ").split())
    tomorrow = today + timedelta(days=1)
    this_month = today.replace(day=1)

    if words in {"last month", "previous month", "the last month", "last full month"}:
        return last_full_month(today)
    if words in {"this month", "month to date", "mtd", "current month"}:
        return make_period(this_month, tomorrow, f"{this_month:%B %Y} so far")
    if words in {"this year", "year to date", "ytd", "current year"}:
        return make_period(date(today.year, 1, 1), tomorrow, f"{today.year} so far")
    if words in {"last year", "previous year"}:
        return make_period(date(today.year - 1, 1, 1), date(today.year, 1, 1), str(today.year - 1))
    if words in {"last quarter", "previous quarter"}:
        this_quarter = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        return _quarter(add_months(this_quarter, -3))
    if words in {"this quarter", "quarter to date", "current quarter"}:
        this_quarter = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        return make_period(this_quarter, tomorrow, f"{_quarter(this_quarter).label} so far")
    if words in SINCE_LAUNCH_PHRASES:
        if ai_period_start is None:
            raise InputNotUnderstoodError(
                "Sunstone cannot tell when AI started from the data, so 'since launch' has no "
                f"start date. Try one of: {PERIOD_EXAMPLES}."
            )
        start = ai_period_start()
        return make_period(start, tomorrow, f"since AI started in {start:%B %Y}")
    if match := _LAST_N.match(words):
        count_text, unit = match.groups()
        count = int(count_text) if count_text.isdigit() else _NUMBER_WORDS.get(count_text)
        if count is None or count < 1:
            raise InputNotUnderstoodError(
                f"Sunstone did not understand {text!r}: say how many as a number, such as "
                "'last 3 months' or 'last 30 days'."
            )
        # Full days and full months, as for "last month": today's charges are still arriving.
        if unit == "month":
            return last_full_months(today, count)
        return make_period(today - timedelta(days=count), today, f"the last {count} full days")
    if match := _YEAR.match(words):
        year = int(match.group(1))
        return make_period(date(year, 1, 1), date(year + 1, 1, 1), str(year))
    if match := _MONTH.match(words):
        start = _checked_month(int(match.group(1)), int(match.group(2)), text)
        return make_period(start, add_months(start, 1))
    if match := _DAY_RANGE.match(words):
        first, last = (_checked_day(value, text) for value in match.groups())
        return make_period(first, last + timedelta(days=1))
    if match := _MONTH_RANGE.match(words):
        first, last = (
            _checked_month(int(value.split("-")[0]), int(value.split("-")[1]), text)
            for value in match.groups()
        )
        return make_period(first, add_months(last, 1))
    if match := _QUARTER.match(words):
        quarter = int(match.group(1) or match.group(4))
        year_text = match.group(2) or match.group(3)
        if year_text:
            return _quarter(date(int(year_text), 3 * quarter - 2, 1))
        start = date(today.year, 3 * quarter - 2, 1)
        return _quarter(start if start <= today else date(today.year - 1, 3 * quarter - 2, 1))
    if (match := _NAMED_MONTH.match(words)) and match.group(1) in MONTH_NUMBERS:
        month = MONTH_NUMBERS[match.group(1)]
        if match.group(2):
            start = month_start(int(match.group(2)), month)
        else:
            start = month_start(today.year, month)
            if start > this_month:
                start = month_start(today.year - 1, month)
        return make_period(start, add_months(start, 1))
    raise InputNotUnderstoodError(
        f"Sunstone did not understand the period {text!r}. Try one of: {PERIOD_EXAMPLES}."
    )


def _quarter(start: date) -> Period:
    quarter = (start.month - 1) // 3 + 1
    end = add_months(start, 3)
    last_month = add_months(end, -1)
    return make_period(start, end, f"Q{quarter} {start.year} ({start:%B} to {last_month:%B})")


def _checked_month(year: int, month: int, text: str) -> date:
    if not 1 <= month <= 12:
        raise InputNotUnderstoodError(
            f"{text!r} has no month {month}. Write a month as YYYY-MM, such as 2026-10."
        )
    return month_start(year, month)


def _checked_day(value: str, text: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as err:
        raise InputNotUnderstoodError(
            f"{value!r} in {text!r} is not a date. Write dates as YYYY-MM-DD, such as "
            "'2026-09-01 to 2026-09-30'."
        ) from err


def period_as_input(period: Period) -> str:
    """The period as words resolve_period reads back to the same dates, for a next step's
    inputs: "2026-11", "2026-06 to 2026-11", or "2026-09-03 to 2026-09-30"."""
    if period.start.day == 1 and period.end.day == 1:
        last_month = add_months(period.end, -1)
        if last_month == period.start:
            return f"{period.start:%Y-%m}"
        return f"{period.start:%Y-%m} to {last_month:%Y-%m}"
    return f"{period.start.isoformat()} to {(period.end - timedelta(days=1)).isoformat()}"
