"""Which Sunstone answers a question in the user's words asks for, matched by fixed phrases.

No model is involved, so the same question always gets the same answers. A question can name
more than one topic ("what did we spend, and is it worth it?"), and each topic it names gets
its answer, in the order of TOPICS. When a more specific topic matches, the broader one it
narrows is dropped: a spend trend replaces plain spend, and value captured replaces value
created. A period in the question ("last month", "October 2026", "since launch") is passed to
the spend answers only: value is always calculated over the whole AI period.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sunstone.services.periods import MONTH_NUMBERS, SINCE_LAUNCH_PHRASES


@dataclass(frozen=True)
class MatchedQuestion:
    """One answer the question asks for: the service that gives it and the period words."""

    tool: str
    period: str | None


@dataclass(frozen=True)
class Topic:
    tool: str
    phrases: re.Pattern[str]
    takes_a_period: bool
    replaces: str | None = None  # the broader topic this one narrows, dropped when both match


def _phrases(phrases: str) -> re.Pattern[str]:
    """Whole words or phrases, separated by "|" in phrases."""
    return re.compile(r"\b(?:" + phrases + r")\b")


# In the order answers are given.
TOPICS = (
    Topic(
        "summarize_spend",
        _phrases(
            "spend|spent|spending|cost|costs|costing|bill|bills|billed|invoice"
            "|invoices|paid|charges"
        ),
        takes_a_period=True,
    ),
    Topic(
        "get_spend_trend",
        _phrases(
            "trend|trends|trending|over time|rising|rise|growing|grow|going up"
            "|going down|falling|month by month|each month|every month|per month"
        ),
        takes_a_period=True,
        replaces="summarize_spend",
    ),
    Topic(
        "quantify_value",
        _phrases(
            "worth it|worth the|roi|return on|pay for itself|pays for itself"
            "|paying for itself|pay off|pays off|payback|value|hours saved|time saved"
            "|saving|savings|saved|save"
        ),
        takes_a_period=False,
    ),
    Topic(
        "compare_value_created_to_captured",
        _phrases(
            "captured|capture|savings real|real savings|real money|cash|budget"
            "|budgets|value gap|bottom line|p&l"
        ),
        takes_a_period=False,
        replaces="quantify_value",
    ),
    Topic(
        "check_data_freshness",
        _phrases(
            "fresh|up to date|stale|last loaded|last updated|data as of|how current"
            "|how old|latest data"
        ),
        takes_a_period=False,
    ),
)

_NUMBER = r"(?:\d+|one|two|three|four|five|six|nine|twelve)"
_MONTH_NAME = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
# Period words resolve_period reads, longest forms first so "last 3 months" wins over
# "last month". A month name needs its year, because "may" is also an ordinary word.
_PERIOD_WORDS = re.compile(
    "|".join(
        [
            *(re.escape(phrase) for phrase in sorted(SINCE_LAUNCH_PHRASES, key=len, reverse=True)),
            rf"(?:last|past|previous)\s+{_NUMBER}\s+(?:full\s+)?(?:day|month)s?",
            r"\d{4}-\d{2}-\d{2}\s*(?:to|until|through)\s*\d{4}-\d{2}-\d{2}",
            r"\d{4}-\d{1,2}\s*(?:to|until|through)\s*\d{4}-\d{1,2}",
            r"last full month|last month|previous month|this month|month to date",
            r"this year|year to date",
            r"q[1-4]\s*\d{4}|\d{4}\s*q[1-4]",
            rf"(?:{_MONTH_NAME})\s+\d{{4}}",
            r"\d{4}-\d{1,2}(?!-?\d)",
        ]
    )
)


def _words(question: str) -> str:
    """Lowercase, without punctuation other than what dates and "p&l" use."""
    return " ".join(re.sub(r"[^a-z0-9&\- ]", " ", question.lower()).split())


def period_words(question: str) -> str | None:
    """The first period the question names, in words resolve_period reads, or None."""
    found = re.search(rf"\b(?:{_PERIOD_WORDS.pattern})\b", _words(question))
    return found.group(0) if found else None


def match_question(question: str) -> list[MatchedQuestion]:
    """The answers the question asks for, in the order of TOPICS; empty when none fits."""
    words = _words(question)
    matched = [topic for topic in TOPICS if topic.phrases.search(words)]
    replaced = {topic.replaces for topic in matched}
    period = period_words(question)
    return [
        MatchedQuestion(topic.tool, period if topic.takes_a_period else None)
        for topic in matched
        if topic.tool not in replaced
    ]
