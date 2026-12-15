"""Value services: is AI making a difference, what is it worth, and did it turn into money.

They read the example company (synthetic) and cover the AI period as the dashboard's five
answers do: spend, usage and staff time on AI limited to the AI period
(company_tables.in_ai_period), every provider, the whole company. Savings are computed for
every use case together and only then filtered, because the re-runs share one random sequence
in use case order; that keeps every figure equal to the dashboard's.

Value figures are float64 estimates (value_calculations), returned to the cent, hours to 0.1,
per-piece figures to 0.01, and percentages to 0.1.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime

import pandas as pd
from pydantic import BaseModel, Field

from sunstone import company_tables
from sunstone.answer_rules import MINIMUM_RECORDS_FOR_A_COMPARISON
from sunstone.data_access.in_memory_data import group_names_of
from sunstone.data_access.sunstone_data import SunstoneData
from sunstone.metric_core import value_calculations as vc
from sunstone.metric_core.holdout_comparison import (
    MEASURE_METRIC,
    MEASURE_UNIT,
    PieceOfWorkMeasure,
    work_finished_in,
)
from sunstone.metric_core.holdout_comparison import (
    compare_to_holdout as compare_measure_to_holdout,
)
from sunstone.metric_core.results import (
    Assumption,
    EvidenceGrade,
    Period,
    SunstoneResult,
    ValueStatus,
)
from sunstone.metric_core.value_capture import (
    CUSTOMERS_RENEWED,
    DEALS_WON,
    compare_created_to_captured,
    outcome_margin_by_team,
    value_created_by_use_case,
)
from sunstone.services.everyday_names import (
    KnownName,
    NameChoice,
    NameKind,
    NameOptions,
    known_names,
    resolve_name,
)
from sunstone.services.input_errors import InputNotUnderstoodError, choose_option
from sunstone.services.next_steps import ResultFacts, TeamGap
from sunstone.services.periods import make_period, period_as_input, resolve_period
from sunstone.services.result_envelope import did_you_mean_result, result_of
from sunstone.services.service_call_log import logged_service_call

logger = logging.getLogger(__name__)

SYNTHETIC_DATA_CAVEAT = (
    "The example company is synthetic: its AI effects come from a simulation's settings, so "
    "these figures show how the measurement works, not what AI does in a real company."
)
PERCENT_DECIMALS = 1


def _cents(amount: float) -> float:
    return round(float(amount), 2)


def _percent(ratio: float | None) -> float | None:
    return None if ratio is None or pd.isna(ratio) else round(ratio * 100, PERCENT_DECIMALS)


# --------------------------------------------------------------------------------------------
# The AI period, names and periods
# --------------------------------------------------------------------------------------------
def value_tables(data: SunstoneData) -> dict[str, pd.DataFrame]:
    """The company's tables with spend and usage limited to the AI period, as the dashboard's
    five answers use them."""
    return company_tables.in_ai_period(data.company_tables())


def ai_period_of(tables: dict[str, pd.DataFrame]) -> Period:
    """From the AI period's first month to the last month with tasks."""
    start = vc.ai_period_start(tables).date()
    end = (company_tables.months_with_tasks(tables)[-1] + pd.offsets.MonthBegin(1)).date()
    return make_period(start, end, vc.ai_period_label(tables))


def _whole_ai_period(text: str | None, ai_period: Period, today: date) -> Period:
    """The AI period, if the words mean all of it; otherwise InputNotUnderstoodError."""
    resolved = resolve_period(
        text, default=ai_period, today=today, ai_period_start=lambda: ai_period.start
    )
    if resolved.start <= ai_period.start and resolved.end >= ai_period.end:
        return ai_period
    raise InputNotUnderstoodError(
        f"These figures cover the whole AI period ({ai_period.label}) in this build; "
        "narrower periods are planned. Leave period empty, or say 'since launch'. "
        "compare_to_holdout can compare a narrower period, such as 'Q3 2026'."
    )


def _team_names(tables: dict[str, pd.DataFrame]) -> dict[str, str]:
    divisions = tables["divisions"]
    return dict(zip(divisions["division_id"], divisions["division_name"], strict=True))


def _use_case_names(tables: dict[str, pd.DataFrame]) -> dict[str, str]:
    use_cases = tables["use_cases"]
    return dict(zip(use_cases["use_case_id"], use_cases["name"], strict=True))


def known_use_cases(tables: dict[str, pd.DataFrame]) -> list[KnownName]:
    return known_names(NameKind.USE_CASE, group_names_of(tables))


def known_teams(tables: dict[str, pd.DataFrame]) -> list[KnownName]:
    return known_names(NameKind.TEAM, group_names_of(tables))


def find_use_case_or_team(query: str, tables: dict[str, pd.DataFrame]) -> KnownName | NameOptions:
    """A use case, a team (when the words name a team rather than a use case), or the options
    when the words fit several. InputNotUnderstoodError lists examples when nothing fits."""
    use_cases = known_use_cases(tables)
    try:
        return resolve_name(query, use_cases, NameKind.USE_CASE)
    except InputNotUnderstoodError:
        pass
    teams = known_teams(tables)
    try:
        return resolve_name(query, teams, NameKind.TEAM)
    except InputNotUnderstoodError as err:
        examples = ", ".join(f"'{item.name}'" for item in use_cases[:4] + teams[:2])
        raise InputNotUnderstoodError(
            f"Sunstone has no use case or team called {query!r}. Try one of: {examples}."
        ) from err


def _team_use_cases_as_options(
    query: str, team: KnownName, tables: dict[str, pd.DataFrame]
) -> NameOptions:
    return NameOptions(
        query=query,
        kind=NameKind.USE_CASE,
        options=tuple(item for item in known_use_cases(tables) if item.team_id == team.id),
    )


def _value_assumptions() -> list[Assumption]:
    return [
        Assumption(
            statement="Staff time is valued at",
            value="each person's loaded hourly cost (pay, benefits and overhead)",
        ),
        Assumption(
            statement="Comparison",
            value="AI-supported work against the comparison group (holdout) in the same months",
        ),
        Assumption(
            statement="How sure",
            value=f"{vc.BOOTSTRAP_RESAMPLES:,} re-runs, fixed seed {vc.BOOTSTRAP_SEED}: clear "
            "at 19 in 20 agreeing, likely at 3 in 4",
        ),
        Assumption(
            statement="Precision",
            value="Float estimates: dollars to the cent, hours to 0.1, per-piece figures to "
            "0.01, percentages to 0.1",
        ),
    ]


# --------------------------------------------------------------------------------------------
# compare_to_holdout
# --------------------------------------------------------------------------------------------
class HoldoutComparisonAnswer(BaseModel):
    use_case: str
    team: str
    measure: str
    measure_unit: str
    with_ai_per_piece: float
    without_ai_per_piece: float
    lift: float = Field(description="Per piece with AI minus per piece without AI.")
    improvement_per_piece: float = Field(description="Positive when AI does better.")
    improvement_percent: float | None = Field(
        description="The improvement as a share of the without-AI figure."
    )
    lift_range_low: float = Field(description="The middle 9 in 10 re-runs of the lift fall ...")
    lift_range_high: float = Field(description="... between low and high.")
    how_sure: str = Field(description="Clear, Likely or Too early to tell.")
    share_of_reruns_agreeing_percent: float
    pieces_with_ai: int
    pieces_without_ai: int


@logged_service_call
def compare_to_holdout(
    use_case: str,
    measure: str = PieceOfWorkMeasure.HOURS,
    period: str | None = None,
    *,
    data: SunstoneData,
    today: date | None = None,
) -> SunstoneResult[HoldoutComparisonAnswer | NameChoice]:
    """Is AI actually making a difference: one measure per piece of work, with AI against the
    comparison group (holdout), the lift, its range over re-runs, and how sure we are."""
    chosen_measure = choose_option(
        PieceOfWorkMeasure, measure, "measure", "measure='hours_per_piece'"
    )
    today = today or datetime.now(UTC).date()
    snapshot = data.snapshot()
    tables = value_tables(data)
    found = find_use_case_or_team(use_case, tables)
    if isinstance(found, KnownName) and found.kind is NameKind.TEAM:
        found = _team_use_cases_as_options(use_case, found, tables)
    if isinstance(found, NameOptions):
        return did_you_mean_result(
            "compare_to_holdout",
            query=use_case,
            options=found,
            input_name="use_case",
            other_inputs={"measure": chosen_measure.value, "period": period},
            snapshot_version=snapshot.version,
            team_names=_team_names(tables),
        )
    ai_period = ai_period_of(tables)
    resolved = resolve_period(
        period, default=ai_period, today=today, ai_period_start=lambda: ai_period.start
    )
    work = vc.pieces_of_work(tables)
    caveats = [SYNTHETIC_DATA_CAVEAT]
    if resolved.start <= ai_period.start and resolved.end >= ai_period.end:
        compared = ai_period
    else:
        start, end = max(resolved.start, ai_period.start), min(resolved.end, ai_period.end)
        if start >= end:
            raise InputNotUnderstoodError(
                f"{resolved.label} is outside the AI period ({ai_period.label}), when the "
                "comparison group exists. Try 'since launch' or a month inside it."
            )
        compared = make_period(start, end)
        work = work_finished_in(work, pd.Timestamp(start), pd.Timestamp(end))
        caveats.append(
            f"Only work finished in {compared.label} is compared; work still in progress at "
            "the data's cut-off is left out."
        )
    try:
        comparison = compare_measure_to_holdout(work, found.id, chosen_measure)
    except ValueError as err:
        raise InputNotUnderstoodError(
            f"{found.name} has no finished pieces of work with AI or without it in "
            f"{compared.label}, so there is nothing to compare. Try a longer period, such as "
            "'since launch'."
        ) from err
    team = _team_names(tables).get(found.team_id or "", found.team_id or "")
    small_sample = (
        min(comparison.pieces_with_ai, comparison.pieces_without_ai)
        < MINIMUM_RECORDS_FOR_A_COMPARISON
    )
    if small_sample:
        caveats.append(
            f"Small sample: {comparison.pieces_with_ai} pieces of work with AI and "
            f"{comparison.pieces_without_ai} without; Sunstone wants at least "
            f"{MINIMUM_RECORDS_FOR_A_COMPARISON} in each group before relying on a comparison."
        )
    without = comparison.per_piece_without_ai
    answer = HoldoutComparisonAnswer(
        use_case=found.name,
        team=team,
        measure=chosen_measure.value,
        measure_unit=MEASURE_UNIT[chosen_measure],
        with_ai_per_piece=round(comparison.per_piece_with_ai, 2),
        without_ai_per_piece=round(without, 2),
        lift=round(comparison.lift, 2),
        improvement_per_piece=round(comparison.improvement_per_piece, 2),
        improvement_percent=_percent(comparison.improvement_per_piece / without)
        if without > 0
        else None,
        lift_range_low=round(comparison.lift_low, 2),
        lift_range_high=round(comparison.lift_high, 2),
        how_sure=comparison.how_sure,
        share_of_reruns_agreeing_percent=_percent(comparison.share_of_reruns_agreeing) or 0.0,
        pieces_with_ai=comparison.pieces_with_ai,
        pieces_without_ai=comparison.pieces_without_ai,
    )
    return result_of(
        "compare_to_holdout",
        inputs={
            "use_case": found.id,
            "measure": chosen_measure.value,
            "period": [compared.start.isoformat(), compared.end.isoformat()],
        },
        snapshot=snapshot,
        answer=answer,
        unit=MEASURE_UNIT[chosen_measure],
        period=compared,
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.REALIZED,
        assumptions=_value_assumptions(),
        caveats=caveats,
        facts=ResultFacts(
            service="compare_to_holdout",
            period=period_as_input(compared),
            measured_use_case=found.name,
            measured_team=team,
            small_sample=small_sample,
            weakest_evidence=EvidenceGrade.MEASURED,
            main_metric=MEASURE_METRIC[chosen_measure],
        ),
    )


# --------------------------------------------------------------------------------------------
# quantify_value
# --------------------------------------------------------------------------------------------
class UseCaseValue(BaseModel):
    use_case: str
    use_case_id: str
    team: str
    pieces_with_ai: int
    pieces_without_ai: int
    hours_saved: float
    staff_time_saved_usd: float
    other_savings_usd: float
    other_savings_kind: str
    value_created_usd: float = Field(description="Staff time saved plus other savings.")
    ai_spend_usd: float = Field(description="Its AI seats and AI model usage (BilledCost).")
    total_cost_of_ai_usd: float
    savings_minus_total_cost_of_ai_usd: float
    verdict: str
    how_sure: str
    share_of_reruns_agreeing_percent: float
    evidence_grade: EvidenceGrade = EvidenceGrade.MEASURED
    value_status: ValueStatus = ValueStatus.REALIZED


class ValueQuantified(BaseModel):
    rows: list[UseCaseValue]
    hours_saved: float
    value_created_usd: float
    total_cost_of_ai_usd: float
    savings_minus_total_cost_of_ai_usd: float
    use_cases_that_pay_for_themselves: int
    use_cases_that_cost_more_than_they_save: int
    use_cases_too_early_to_tell: int


@logged_service_call
def quantify_value(
    use_case: str | None = None,
    team: str | None = None,
    period: str | None = None,
    *,
    data: SunstoneData,
    today: date | None = None,
) -> SunstoneResult[ValueQuantified | NameChoice]:
    """What the difference is worth in dollars, per use case: hours saved, staff time saved,
    other savings, value created, the total cost of AI, savings minus that cost, and the
    verdict, as on the dashboard's Use cases page."""
    today = today or datetime.now(UTC).date()
    snapshot = data.snapshot()
    tables = value_tables(data)
    ai_period = _whole_ai_period(period, ai_period_of(tables), today)
    team_names = _team_names(tables)
    use_case_ids: set[str] | None = None
    team_ids: set[str] | None = None
    for query, input_name in ((use_case, "use_case"), (team, "team")):
        if not query:
            continue
        found = (
            find_use_case_or_team(query, tables)
            if input_name == "use_case"
            else resolve_name(query, known_teams(tables), NameKind.TEAM)
        )
        if isinstance(found, NameOptions):
            return did_you_mean_result(
                "quantify_value",
                query=query,
                options=found,
                input_name=input_name,
                other_inputs={"use_case": use_case, "team": team, "period": period}
                | {input_name: None},
                snapshot_version=snapshot.version,
                team_names=team_names,
            )
        if found.kind is NameKind.TEAM:
            team_ids = {found.id}
        else:
            use_case_ids = {found.id}

    savings = vc.use_case_savings(tables)  # every use case, so the re-runs match the dashboard
    created = value_created_by_use_case(savings)
    names = _use_case_names(tables)
    is_shown = pd.Series(True, index=savings.index)
    if use_case_ids:
        is_shown &= savings["use_case_id"].isin(use_case_ids)
    if team_ids:
        is_shown &= savings["division_id"].isin(team_ids)
    shown = savings[is_shown]
    if shown.empty:
        raise InputNotUnderstoodError(
            "No use case matches both that use case and that team. Give one of them, such as "
            "team='Customer Support'."
        )
    rows = [
        UseCaseValue(
            use_case=names[row.use_case_id],
            use_case_id=row.use_case_id,
            team=team_names.get(row.division_id, row.division_id),
            pieces_with_ai=int(row.pieces_with_ai),
            pieces_without_ai=int(row.pieces_without_ai),
            hours_saved=round(row.hours_saved, 1),
            staff_time_saved_usd=_cents(row.staff_time_saved_usd),
            other_savings_usd=_cents(row.other_savings_usd),
            other_savings_kind=str(row.other_savings_kind),
            value_created_usd=_cents(created[row.use_case_id]),
            ai_spend_usd=_cents(row.ai_spend_usd),
            total_cost_of_ai_usd=_cents(row.total_cost_of_ai_usd),
            savings_minus_total_cost_of_ai_usd=_cents(row.savings_minus_ai_cost_usd),
            verdict=str(row.verdict),
            how_sure=str(row.how_sure),
            share_of_reruns_agreeing_percent=_percent(row.share_of_reruns_agreeing) or 0.0,
        )
        for row in shown.itertuples(index=False)
    ]
    answer = ValueQuantified(
        rows=rows,
        hours_saved=round(float(shown["hours_saved"].sum()), 1),
        value_created_usd=_cents(created[shown["use_case_id"]].sum()),
        total_cost_of_ai_usd=_cents(shown["total_cost_of_ai_usd"].sum()),
        savings_minus_total_cost_of_ai_usd=_cents(shown["savings_minus_ai_cost_usd"].sum()),
        use_cases_that_pay_for_themselves=int((shown["verdict"] == vc.PAYS_FOR_ITSELF).sum()),
        use_cases_that_cost_more_than_they_save=int(
            (shown["verdict"] == vc.COSTS_MORE_THAN_IT_SAVES).sum()
        ),
        use_cases_too_early_to_tell=int((shown["verdict"] == vc.TOO_EARLY_TO_TELL).sum()),
    )
    small = [
        row.use_case
        for row in rows
        if min(row.pieces_with_ai, row.pieces_without_ai) < MINIMUM_RECORDS_FOR_A_COMPARISON
    ]
    caveats = [SYNTHETIC_DATA_CAVEAT]
    if small:
        caveats.append(
            f"Small samples (fewer than {MINIMUM_RECORDS_FOR_A_COMPARISON} pieces of work in a "
            f"group): {', '.join(small)}."
        )
    if answer.use_cases_too_early_to_tell:
        caveats.append(
            f"{answer.use_cases_too_early_to_tell} use case(s) are too early to tell: the "
            "re-runs disagree too often on whether they pay for themselves."
        )
    single = rows[0] if len(rows) == 1 else None
    return result_of(
        "quantify_value",
        inputs={
            "use_case": sorted(use_case_ids) if use_case_ids else None,
            "team": sorted(team_ids) if team_ids else None,
            "period": [ai_period.start.isoformat(), ai_period.end.isoformat()],
        },
        snapshot=snapshot,
        answer=answer,
        unit="USD",
        period=ai_period,
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.REALIZED,
        assumptions=_value_assumptions()
        + [
            Assumption(
                statement="Total cost of AI",
                value="AI seats split by AI requests, model usage by usage on each use case's "
                "tasks, shared costs by share of AI spend; billed cost and staff cost",
            )
        ],
        caveats=caveats,
        facts=ResultFacts(
            service="quantify_value",
            measured_use_case=single.use_case if single else None,
            measured_team=single.team if single else None,
            small_sample=bool(small),
            weakest_evidence=EvidenceGrade.MEASURED,
            main_metric="savings_minus_total_cost_of_ai",
        ),
    )


# --------------------------------------------------------------------------------------------
# compare_value_created_to_captured
# --------------------------------------------------------------------------------------------
class UseCaseCreated(BaseModel):
    use_case: str
    hours_saved: float
    value_created_usd: float
    verdict: str


class TeamCreatedAgainstCaptured(BaseModel):
    team: str
    team_id: str
    value_created_usd: float = Field(description="Measured, realized.")
    value_captured_usd: float | None = Field(description="Cash saved: estimated, realized.")
    value_gap_usd: float | None = Field(description="Created minus captured.")
    capture_rate_percent: float | None = Field(
        description="Captured over created; none when nothing was created."
    )
    overtime_and_contractor_saving_usd: float | None
    avoided_hire_saving_usd: float | None
    use_cases: list[UseCaseCreated]
    margin_of_extra_deals_won_usd: float | None = Field(
        description="Beside the comparison, not in it: measured, realized."
    )
    margin_of_extra_customers_renewed_usd: float | None = Field(
        description="Beside the comparison, not in it: measured, projected (a year of margin)."
    )
    where_the_chain_stopped: str


class FigureGrade(BaseModel):
    figure: str
    evidence_grade: EvidenceGrade
    value_status: ValueStatus


class CreatedAgainstCaptured(BaseModel):
    rows: list[TeamCreatedAgainstCaptured]
    value_created_usd: float
    value_captured_usd: float | None
    value_gap_usd: float | None
    capture_rate_percent: float | None
    figure_grades: list[FigureGrade]


FIGURE_GRADES = [
    FigureGrade(
        figure="value_created_usd",
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.REALIZED,
    ),
    FigureGrade(
        figure="value_captured_usd",
        evidence_grade=EvidenceGrade.ESTIMATED,
        value_status=ValueStatus.REALIZED,
    ),
    FigureGrade(
        figure="value_gap_usd and capture_rate_percent",
        evidence_grade=EvidenceGrade.ESTIMATED,
        value_status=ValueStatus.REALIZED,
    ),
    FigureGrade(
        figure="margin_of_extra_deals_won_usd",
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.REALIZED,
    ),
    FigureGrade(
        figure="margin_of_extra_customers_renewed_usd",
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.PROJECTED,
    ),
]


def where_the_chain_stopped(
    value_created: float, value_captured: float | None, hours_saved: float
) -> str:
    """Where value stopped on its way from the work to the budget, in plain words."""
    if value_created <= 0:
        return (
            "AI created no measurable value for this team over the AI period, so there was "
            "nothing to capture."
        )
    if value_captured is None:
        return "There is no overtime, contractor or headcount data for this team."
    if value_captured <= 0:
        return (
            f"{hours_saved:,.0f} hours were saved, but overtime and contractor spend did not "
            "fall below the average month before AI and no planned hire was avoided: the "
            "saving has not reached the budget."
        )
    if value_captured < value_created:
        return (
            f"Part of the value reached the budget: {value_captured / value_created:.0%} of it "
            "shows as lower overtime and contractor spend or hires not needed."
        )
    return (
        "Spending fell by at least the value created; busy seasons and people leaving also "
        "move overtime, so not all of it may be AI's doing."
    )


@logged_service_call
def compare_value_created_to_captured(
    team: str | None = None,
    period: str | None = None,
    *,
    data: SunstoneData,
    today: date | None = None,
) -> SunstoneResult[CreatedAgainstCaptured | NameChoice]:
    """Did the improvement turn into money: per team, value created against value captured
    (cash saved), the gap and the capture rate, each use case's created value under its team,
    and deal and renewal margin beside them."""
    today = today or datetime.now(UTC).date()
    snapshot = data.snapshot()
    tables = value_tables(data)
    ai_period = _whole_ai_period(period, ai_period_of(tables), today)
    team_names = _team_names(tables)
    team_ids: set[str] | None = None
    if team:
        found = resolve_name(team, known_teams(tables), NameKind.TEAM)
        if isinstance(found, NameOptions):
            return did_you_mean_result(
                "compare_value_created_to_captured",
                query=team,
                options=found,
                input_name="team",
                other_inputs={"period": period},
                snapshot_version=snapshot.version,
            )
        team_ids = {found.id}

    savings = vc.use_case_savings(tables)
    cash = vc.cash_saved(tables)
    renewals = vc.effect_on_renewals(tables)
    deals = vc.effect_on_deals(tables)
    margins = outcome_margin_by_team(
        vc.how_outcomes_are_shared(tables, renewals, deals), tables["use_cases"]
    )
    created = value_created_by_use_case(savings)
    names = _use_case_names(tables)

    def margin(division_id: str, outcome: str) -> float | None:
        found = margins[(margins["division_id"] == division_id) & (margins["outcome"] == outcome)]
        return None if found.empty else _cents(found["margin_usd"].sum())

    rows = []
    for capture in compare_created_to_captured(savings, cash):
        if team_ids and capture.division_id not in team_ids:
            continue
        team_savings = savings[savings["division_id"] == capture.division_id]
        has_cash = capture.division_id in cash.index
        rows.append(
            TeamCreatedAgainstCaptured(
                team=team_names.get(capture.division_id, capture.division_id),
                team_id=capture.division_id,
                value_created_usd=_cents(capture.value_created_usd),
                value_captured_usd=None
                if capture.value_captured_usd is None
                else _cents(capture.value_captured_usd),
                value_gap_usd=None
                if capture.value_gap_usd is None
                else _cents(capture.value_gap_usd),
                capture_rate_percent=_percent(capture.capture_rate),
                overtime_and_contractor_saving_usd=_cents(
                    cash.loc[capture.division_id, "overtime_and_contractor_saving_usd"]
                )
                if has_cash
                else None,
                avoided_hire_saving_usd=_cents(
                    cash.loc[capture.division_id, "avoided_hire_saving_usd"]
                )
                if has_cash
                else None,
                use_cases=[
                    UseCaseCreated(
                        use_case=names[row.use_case_id],
                        hours_saved=round(row.hours_saved, 1),
                        value_created_usd=_cents(created[row.use_case_id]),
                        verdict=str(row.verdict),
                    )
                    for row in team_savings.itertuples(index=False)
                ],
                margin_of_extra_deals_won_usd=margin(capture.division_id, DEALS_WON),
                margin_of_extra_customers_renewed_usd=margin(
                    capture.division_id, CUSTOMERS_RENEWED
                ),
                where_the_chain_stopped=where_the_chain_stopped(
                    capture.value_created_usd,
                    capture.value_captured_usd,
                    float(team_savings["hours_saved"].sum()),
                ),
            )
        )
    with_cash = [row for row in rows if row.value_captured_usd is not None]
    created_with_cash = sum(row.value_created_usd for row in with_cash)
    captured_total = sum(row.value_captured_usd or 0.0 for row in with_cash) if with_cash else None
    answer = CreatedAgainstCaptured(
        rows=rows,
        value_created_usd=_cents(sum(row.value_created_usd for row in rows)),
        value_captured_usd=None if captured_total is None else _cents(captured_total),
        value_gap_usd=None
        if captured_total is None
        else _cents(created_with_cash - captured_total),
        capture_rate_percent=_percent(captured_total / created_with_cash)
        if captured_total is not None and created_with_cash > 0
        else None,
        figure_grades=FIGURE_GRADES,
    )
    caveats = [
        SYNTHETIC_DATA_CAVEAT,
        "Value captured (cash saved) shows what happened to each team's overtime, contractor "
        "and hiring spend against the months before AI; busy seasons and people leaving move "
        "it too, so it is estimated, not measured.",
        "Renewal margin is projected (a year of the extra customers' margin) and deal margin "
        "is realized; both are shown beside the comparison and never added to it.",
        "Payment errors caught count in value created only.",
    ]
    if len(with_cash) < len(rows):
        caveats.append(
            "Teams without overtime, contractor or headcount data are left out of the captured "
            "total, the gap and the rate."
        )
    gaps = tuple(
        TeamGap(
            team=row.team,
            use_cases=tuple(
                use_case.use_case
                for use_case in sorted(row.use_cases, key=lambda each: -each.value_created_usd)
            ),
            gap_usd=row.value_gap_usd,
        )
        for row in rows
        if row.value_gap_usd is not None and row.value_gap_usd > 0
    )
    return result_of(
        "compare_value_created_to_captured",
        inputs={
            "team": sorted(team_ids) if team_ids else None,
            "period": [ai_period.start.isoformat(), ai_period.end.isoformat()],
        },
        snapshot=snapshot,
        answer=answer,
        unit="USD",
        period=ai_period,
        evidence_grade=EvidenceGrade.ESTIMATED,
        value_status=ValueStatus.REALIZED,
        assumptions=_value_assumptions()
        + [
            Assumption(
                statement="Value created",
                value="staff time saved plus other savings, measured against the comparison group",
            ),
            Assumption(
                statement="Value captured",
                value="overtime and contractor spend below the team's average month before AI, "
                "plus planned hires not needed at a month of their annual cost each",
            ),
        ],
        caveats=caveats,
        facts=ResultFacts(
            service="compare_value_created_to_captured",
            teams_with_gap=gaps,
            weakest_evidence=EvidenceGrade.ESTIMATED,
            main_metric="capture_rate",
        ),
    )
