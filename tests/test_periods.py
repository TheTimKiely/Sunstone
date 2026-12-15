"""Natural periods: each phrase resolves to the dates a person means (start included, end
not), worked out by hand for a fixed today."""

from datetime import date

import pytest

from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.periods import (
    last_full_month,
    last_full_months,
    period_as_input,
    resolve_period,
)

TODAY = date(2026, 12, 14)
DEFAULT = last_full_month(TODAY)
AI_START = date(2026, 5, 1)


def resolve(text):
    return resolve_period(text, default=DEFAULT, today=TODAY, ai_period_start=lambda: AI_START)


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("last month", date(2026, 11, 1), date(2026, 12, 1)),
        ("this month", date(2026, 12, 1), date(2026, 12, 15)),
        ("2026-10", date(2026, 10, 1), date(2026, 11, 1)),
        ("October 2026", date(2026, 10, 1), date(2026, 11, 1)),
        ("oct", date(2026, 10, 1), date(2026, 11, 1)),
        ("Q3 2026", date(2026, 7, 1), date(2026, 10, 1)),
        ("2026 Q3", date(2026, 7, 1), date(2026, 10, 1)),
        ("last quarter", date(2026, 7, 1), date(2026, 10, 1)),
        ("last 3 months", date(2026, 9, 1), date(2026, 12, 1)),
        ("past three months", date(2026, 9, 1), date(2026, 12, 1)),
        ("last 7 days", date(2026, 12, 7), date(2026, 12, 14)),
        ("this year", date(2026, 1, 1), date(2026, 12, 15)),
        ("last year", date(2025, 1, 1), date(2026, 1, 1)),
        ("2025", date(2025, 1, 1), date(2026, 1, 1)),
        ("since launch", AI_START, date(2026, 12, 15)),
        ("2026-09-01 to 2026-09-30", date(2026, 9, 1), date(2026, 10, 1)),
        ("2026-06 to 2026-11", date(2026, 6, 1), date(2026, 12, 1)),
    ],
)
def test_a_phrase_means_these_dates(text, start, end):
    period = resolve(text)

    assert (period.start, period.end) == (start, end)


def test_no_words_means_the_default():
    assert resolve(None) == DEFAULT
    assert resolve("  ") == DEFAULT


def test_the_last_full_months_end_where_this_month_starts():
    period = last_full_months(TODAY, 6)

    assert (period.start, period.end) == (date(2026, 6, 1), date(2026, 12, 1))
    assert period.label == "June to November 2026"


@pytest.mark.parametrize(
    "text", ["2026-11", "2026-06 to 2026-11", "2026-09-03 to 2026-09-30", "Q3 2026"]
)
def test_a_period_written_back_as_input_reads_as_the_same_dates(text):
    period = resolve(text)

    assert resolve(period_as_input(period)) == period.model_copy(
        update={"label": resolve(period_as_input(period)).label}
    )


def test_since_launch_reads_the_ai_start_only_when_asked():
    def no_ai_start():
        raise AssertionError("read the AI start without need")

    period = resolve_period(
        "last month", default=DEFAULT, today=TODAY, ai_period_start=no_ai_start
    )

    assert period.start == date(2026, 11, 1)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("whenever", "Try one of"),
        ("2026-13", "has no month 13"),
        ("2026-09-31 to 2026-10-05", "is not a date"),
        ("2026-10-05 to 2026-09-01", "ends before it starts"),
    ],
)
def test_words_it_cannot_read_are_refused_with_examples(text, reason):
    with pytest.raises(InputNotUnderstoodError, match=reason):
        resolve(text)
