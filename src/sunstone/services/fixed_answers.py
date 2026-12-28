"""Answers Sunstone writes itself, for prompts whose text Claude shows to the user as written.

Each function calls the same service the matching tool calls and lays its result out as
Markdown: the headline, a table, what to know (caveats and assumptions), the source line and
the follow-up questions. Claude has nothing to look up or calculate, so the figures are
Sunstone's. Money is shown as the result holds it: spend as exact decimal text, value in
dollars to the cent.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sunstone.data_access.sunstone_data import SunstoneData
from sunstone.local_time import local_text
from sunstone.metric_core.results import SunstoneResult
from sunstone.services import data_trust, spend, value
from sunstone.services.everyday_names import NameChoice
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.question_matching import match_question

SHOW_AS_WRITTEN = (
    "Show the answer below to the user exactly as written, then stop. Do not call any tools, "
    "and do not add figures, estimates or commentary of your own.\n\n"
)
NOT_REPORTED = "not reported"
NOT_MEASURED = "not measured"
ANSWER_SEPARATOR = "\n\n---\n\n"
MENU = """\
Sunstone answers questions like these:

- How much did we spend on AI last month? (or the prompt `ai_spend_last_month`, with an
  optional month such as 2026-10)
- Is AI spend rising since launch?
- Is AI worth it?
- Are the savings real? Did it hit the budget? (or the prompt `value_created_vs_captured`,
  with an optional team such as help desk)
- Is the data up to date?

Ask again in words like these, or use one of the prompts named."""


# Figures -------------------------------------------------------------------------------------


def exact(amount: str | None) -> str:
    """Exact decimal text with thousands separators, every stored decimal place kept."""
    return NOT_REPORTED if amount is None else f"{Decimal(amount):,}"


def signed_exact(amount: str | None) -> str:
    if amount is None:
        return NOT_REPORTED
    number = Decimal(amount)
    return f"+{number:,}" if number > 0 else f"{number:,}"


def dollars(amount: float | None) -> str:
    """Dollars to the cent, the sign before the dollar sign: -$1,234.50."""
    if amount is None:
        return NOT_MEASURED
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def percent(share: float | None, *, signed: bool = False) -> str:
    if share is None:
        return NOT_MEASURED
    return f"{share:+.1f}%" if signed else f"{share:.1f}%"


def local(moment: datetime | None) -> str:
    return "never" if moment is None else local_text(moment)


def figure_name(field: str) -> str:
    """A result field's name in words: "value_gap_usd" is "Value gap"."""
    words = field.replace("_usd", "").replace("_percent", "").replace("_", " ")
    return words[:1].upper() + words[1:]


def _table(header: Iterable[str], rows: Iterable[Iterable[Any]], numeric_from: int) -> str:
    """A Markdown table, its columns from numeric_from on aligned right."""
    header = list(header)
    alignment = ["---" if i < numeric_from else "---:" for i in range(len(header))]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(alignment) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def _footer(result: SunstoneResult[Any]) -> str:
    """What to know, the source line and the follow-up questions, shared by every answer."""
    notes = [*result.caveats, *(f"{a.statement}: {a.value}" for a in result.assumptions)]
    parts = []
    if notes:
        parts.append("**What to know**\n" + "\n".join(f"- {note}" for note in notes))
    parts.append(result.source)
    if result.next_steps:
        parts.append(
            "**You could ask next**\n"
            + "\n".join(f"- {step.question}" for step in result.next_steps)
        )
    return "\n\n".join(parts)


def _name_choice_text(choice: NameChoice, result: SunstoneResult[Any]) -> str:
    options = ", ".join(f"{row.name} ({row.kind})" for row in choice.rows)
    return (
        f"{result.caveats[0] if result.caveats else 'That name fits more than one thing.'}\n\n"
        f"Did you mean: {options}? Ask again with one of them.\n\n{result.source}"
    )


# One answer per service ----------------------------------------------------------------------


def spend_text(result: SunstoneResult[spend.SpendSummary]) -> str:
    summary = result.answer
    currency = summary.currency or "USD"
    label = result.period.label if result.period else ""
    grouping = summary.group_by.replace("_", " ").capitalize()
    lines = [
        f"**AI spend, {label}**",
        "",
        f"Total: {currency} {exact(summary.total)} from {summary.charges} charges "
        f"(cost basis {result.cost_basis.value if result.cost_basis else NOT_REPORTED}).",
        f"Compared with {summary.previous_period.label}: {currency} "
        f"{exact(summary.previous_total)}, a change of {signed_exact(summary.change)}"
        + (
            f" ({percent(summary.change_percent, signed=True)})."
            if summary.change_percent is not None
            else "."
        ),
        "",
        _table(
            [grouping, f"Amount ({currency})", "Share of total", "Charges"],
            (
                [row.group, exact(row.amount), percent(row.share_of_total_percent), row.charges]
                for row in summary.rows
            ),
            numeric_from=1,
        ),
    ]
    return "\n".join(lines) + "\n\n" + _footer(result)


def trend_text(result: SunstoneResult[spend.SpendTrend]) -> str:
    trend = result.answer
    currency = trend.currency or "USD"
    label = result.period.label if result.period else ""
    lines = [
        f"**AI spend by {trend.granularity}, {label}**",
        "",
        f"Total: {currency} {exact(trend.total)} "
        f"(cost basis {result.cost_basis.value if result.cost_basis else NOT_REPORTED}). "
        f"Compared with {trend.previous_period.label}: {currency} {exact(trend.previous_total)}, "
        f"a change of {signed_exact(trend.change)}.",
        "",
        _table(
            [trend.granularity.capitalize(), f"Amount ({currency})", "Charges", "Complete"],
            (
                [row.label, exact(row.amount), row.charges, "no" if row.is_partial else "yes"]
                for row in trend.rows
            ),
            numeric_from=1,
        ),
    ]
    return "\n".join(lines) + "\n\n" + _footer(result)


def value_text(result: SunstoneResult[value.ValueQuantified]) -> str:
    quantified = result.answer
    label = result.period.label if result.period else ""
    lines = [
        f"**Is AI worth it? {label}**",
        "",
        f"Value created: {dollars(quantified.value_created_usd)}, from "
        f"{quantified.hours_saved:,.1f} hours saved. Total cost of AI: "
        f"{dollars(quantified.total_cost_of_ai_usd)}. Savings minus the total cost of AI: "
        f"{dollars(quantified.savings_minus_total_cost_of_ai_usd)}.",
        f"{quantified.use_cases_that_pay_for_themselves} use cases pay for themselves, "
        f"{quantified.use_cases_that_cost_more_than_they_save} cost more than they save, and "
        f"{quantified.use_cases_too_early_to_tell} are too early to tell.",
        f"Evidence: {result.evidence_grade.value if result.evidence_grade else NOT_REPORTED}, "
        f"{result.value_status.value if result.value_status else NOT_REPORTED}.",
        "",
        _table(
            [
                "Use case",
                "Team",
                "Hours saved",
                "Value created",
                "Total cost of AI",
                "Savings minus cost",
                "Verdict",
                "How sure",
            ],
            (
                [
                    row.use_case,
                    row.team,
                    f"{row.hours_saved:,.1f}",
                    dollars(row.value_created_usd),
                    dollars(row.total_cost_of_ai_usd),
                    dollars(row.savings_minus_total_cost_of_ai_usd),
                    row.verdict,
                    row.how_sure,
                ]
                for row in quantified.rows
            ),
            numeric_from=2,
        ),
    ]
    return "\n".join(lines) + "\n\n" + _footer(result)


def created_vs_captured_text(result: SunstoneResult[value.CreatedAgainstCaptured]) -> str:
    compared = result.answer
    label = result.period.label if result.period else ""
    margins = [
        f"- {team.team}: extra deals won {dollars(team.margin_of_extra_deals_won_usd)}, "
        f"extra customers renewed {dollars(team.margin_of_extra_customers_renewed_usd)}"
        for team in compared.rows
        if team.margin_of_extra_deals_won_usd is not None
        or team.margin_of_extra_customers_renewed_usd is not None
    ]
    lines = [
        f"**Value created against value captured, {label}**",
        "",
        f"Value created: {dollars(compared.value_created_usd)}. Value captured (cash saved): "
        f"{dollars(compared.value_captured_usd)}. Gap: {dollars(compared.value_gap_usd)}. "
        f"Capture rate: {percent(compared.capture_rate_percent)}.",
        "",
        _table(
            ["Team", "Value created", "Value captured", "Gap", "Capture rate"],
            (
                [
                    team.team,
                    dollars(team.value_created_usd),
                    dollars(team.value_captured_usd),
                    dollars(team.value_gap_usd),
                    percent(team.capture_rate_percent),
                ]
                for team in compared.rows
            ),
            numeric_from=1,
        ),
        "",
        "**Where the chain stopped**\n"
        + "\n".join(f"- {team.team}: {team.where_the_chain_stopped}" for team in compared.rows),
        "",
        "**Evidence**\n"
        + "\n".join(
            f"- {figure_name(grade.figure)}: {grade.evidence_grade.value}, "
            f"{grade.value_status.value}"
            for grade in compared.figure_grades
        ),
    ]
    if margins:
        lines += [
            "",
            "**Margin from extra deals and renewals, shown beside the figures above and never "
            "added to them**",
            *margins,
        ]
    return "\n".join(lines) + "\n\n" + _footer(result)


def freshness_text(result: SunstoneResult[data_trust.DataFreshness]) -> str:
    freshness = result.answer
    lines = [
        "**How fresh the data is**",
        "",
        _table(
            ["Kind of data", "What it is", "Loads", "Last loaded"],
            (
                [row.kind, row.what_it_is, row.loads, local(row.last_loaded_at)]
                for row in freshness.rows
            ),
            numeric_from=2,
        ),
    ]
    if freshness.billing_months:
        lines += [
            "",
            _table(
                ["Provider", "Billing month", "Status", "Charges", "Data through"],
                (
                    [m.provider, m.billing_period, m.status, m.charges, local(m.data_through)]
                    for m in freshness.billing_months
                ),
                numeric_from=3,
            ),
        ]
    return "\n".join(lines) + "\n\n" + _footer(result)


def _answer_text(result: SunstoneResult[Any]) -> str:
    """The answer laid out for its kind of result."""
    if isinstance(result.answer, NameChoice):
        return _name_choice_text(result.answer, result)
    for answer_type, text_of in (
        (spend.SpendSummary, spend_text),
        (spend.SpendTrend, trend_text),
        (value.ValueQuantified, value_text),
        (value.CreatedAgainstCaptured, created_vs_captured_text),
        (data_trust.DataFreshness, freshness_text),
    ):
        if isinstance(result.answer, answer_type):
            return text_of(result)
    raise TypeError(f"No fixed answer is laid out for {type(result.answer).__name__}.")


# The prompts' answers ------------------------------------------------------------------------


def ai_spend_answer(
    month: str | None = None, *, data: SunstoneData, today: date | None = None
) -> str:
    """AI spend for a month (the last full month by default), by provider, EffectiveCost."""
    result = spend.summarize_spend(period=month or "last month", data=data, today=today)
    return SHOW_AS_WRITTEN + _answer_text(result)


def value_created_vs_captured_answer(
    team: str | None = None, *, data: SunstoneData, today: date | None = None
) -> str:
    """Value created against value captured over the whole AI period, for one team or all."""
    result = value.compare_value_created_to_captured(team=team or None, data=data, today=today)
    return SHOW_AS_WRITTEN + _answer_text(result)


def ask_sunstone_answer(question: str, *, data: SunstoneData, today: date | None = None) -> str:
    """Sunstone's answers to a question in the user's words, matched by phrases; the list of
    questions Sunstone answers when none matches. Raises InputNotUnderstoodError for no
    question at all, and for period words the services cannot read."""
    if not question.strip():
        raise InputNotUnderstoodError(
            "Type the question after the command, for example: "
            "ask_sunstone How much did we spend on AI last month?"
        )
    matched = match_question(question)
    if not matched:
        return (
            SHOW_AS_WRITTEN
            + f'Sunstone did not match this question to one it answers: "{question.strip()}"'
            + "\n\n"
            + MENU
        )
    services = {
        "summarize_spend": lambda period: spend.summarize_spend(
            period=period, data=data, today=today
        ),
        "get_spend_trend": lambda period: spend.get_spend_trend(
            period=period, data=data, today=today
        ),
        "quantify_value": lambda _: value.quantify_value(data=data, today=today),
        "compare_value_created_to_captured": lambda _: value.compare_value_created_to_captured(
            data=data, today=today
        ),
        "check_data_freshness": lambda _: data_trust.check_data_freshness(data=data),
    }
    answers = [_answer_text(services[match.tool](match.period)) for match in matched]
    return SHOW_AS_WRITTEN + ANSWER_SEPARATOR.join(answers)
