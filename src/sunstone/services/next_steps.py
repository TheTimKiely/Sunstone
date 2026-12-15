"""The next_steps rules: two or three follow-up questions for every answer.

Every rule is in this module. A service describes what its result shows as ResultFacts, and
next_steps_for picks the follow-ups:

    When the result shows                      Suggested next steps
    A name that fits several things            The same question with each option
    Spend rose beyond the threshold            On which days; which services drove it; did
                                               the extra spend create value
    Value measured for a use case              Did it show up in the team's budget; how it
                                               compares with spend on it
    A gap between created and captured value   Where the gap sits by use case; whether the
                                               use case does better per piece of work
    A small sample, or estimated or assumed    How the number was produced; what the metric
    evidence                                   means; how current the data is

Rules fire in that order; when fewer than two steps result, the service's own general
follow-ups fill in. Only tools in this build are named (TOOLS_SUGGESTED, checked by a test
against the server). The threshold is in src/sunstone/config/mcp_server.toml.
"""

from __future__ import annotations

import functools
import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path

from sunstone.metric_core.results import EvidenceGrade, NextStep

logger = logging.getLogger(__name__)

MCP_SERVER_SETTINGS_PATH = Path(__file__).resolve().parents[1] / "config" / "mcp_server.toml"
MINIMUM_STEPS = 2
MAXIMUM_STEPS = 3


@dataclass(frozen=True)
class TeamGap:
    """A team whose value created is more than its value captured."""

    team: str  # the team's name
    use_cases: tuple[str, ...]  # its use cases' names
    gap_usd: float


@dataclass(frozen=True)
class NameChoiceFacts:
    """A name that fit several things: each option becomes a next step that asks again."""

    input_name: str  # the tool input that held the name, such as use_case
    options: tuple[str, ...]  # the official names to offer
    other_inputs: tuple[tuple[str, str], ...] = ()  # the call's other inputs, kept as they were


@dataclass(frozen=True)
class ResultFacts:
    """What a result shows, as far as the rules need to know."""

    service: str
    result_id: str | None = None
    name_choice: NameChoiceFacts | None = None
    period: str | None = None  # the period as a tool input, such as "2026-11"
    spend_change_ratio: float | None = None
    measured_use_case: str | None = None  # a use case's name, when value was measured for it
    measured_team: str | None = None  # that use case's team
    teams_with_gap: tuple[TeamGap, ...] = ()
    small_sample: bool = False
    weakest_evidence: EvidenceGrade | None = None
    main_metric: str | None = None  # the catalog name of the answer's main metric


@functools.cache
def spend_rise_threshold() -> float:
    """The share by which spend must rise before Sunstone suggests finding out why."""
    settings = tomllib.loads(MCP_SERVER_SETTINGS_PATH.read_text(encoding="utf-8"))
    threshold = settings["next_steps"]["spend_rise_threshold"]
    if not isinstance(threshold, int | float) or not 0 < threshold < 10:
        raise ValueError(
            f"spend_rise_threshold in {MCP_SERVER_SETTINGS_PATH} must be a share above 0, "
            f"such as 0.10 for 10%; it is {threshold!r}"
        )
    logger.info("Spend rise threshold for next steps: %.0f%%.", threshold * 100)
    return float(threshold)


def _with_period(inputs: dict, period: str | None) -> dict:
    return {**inputs, "period": period} if period else inputs


def _choose_a_name(facts: ResultFacts) -> list[NextStep]:
    """Did you mean: ask the same tool again with each option."""
    choice = facts.name_choice
    if choice is None:
        return []
    return [
        NextStep(
            question=f"Did you mean {option}?",
            tool=facts.service,
            inputs={**dict(choice.other_inputs), choice.input_name: option},
        )
        for option in choice.options
    ]


def _spend_rose(facts: ResultFacts, threshold: float) -> list[NextStep]:
    if facts.spend_change_ratio is None or facts.spend_change_ratio <= threshold:
        return []
    rise = f"{facts.spend_change_ratio:.0%}"
    return [
        NextStep(
            question=f"Spend rose {rise}. On which days did it rise?",
            tool="get_spend_trend",
            inputs=_with_period({"granularity": "day"}, facts.period),
        ),
        NextStep(
            question="Which services drove the rise?",
            tool="summarize_spend",
            inputs=_with_period({"group_by": "service"}, facts.period),
        ),
        NextStep(
            question="Did the extra spend create value?",
            tool="quantify_value",
            inputs={},
        ),
    ]


def _value_measured(facts: ResultFacts) -> list[NextStep]:
    if facts.measured_use_case is None:
        return []
    steps = []
    if facts.measured_team:
        steps.append(
            NextStep(
                question=f"Did that value show up in {facts.measured_team}'s budget?",
                tool="compare_value_created_to_captured",
                inputs={"team": facts.measured_team},
            )
        )
    steps.append(
        NextStep(
            question=f"How does it compare with what we spend on {facts.measured_use_case}?",
            tool="summarize_spend",
            inputs={"group_by": "use_case", "period": "since launch"},
        )
    )
    return steps


def _value_gap(facts: ResultFacts) -> list[NextStep]:
    if not facts.teams_with_gap:
        return []
    largest = max(facts.teams_with_gap, key=lambda gap: gap.gap_usd)
    steps = [
        NextStep(
            question=f"Where does {largest.team}'s gap sit by use case, and which of its use "
            "cases pay for themselves?",
            tool="quantify_value",
            inputs={"team": largest.team},
        )
    ]
    if largest.use_cases:
        steps.append(
            NextStep(
                question=f"Does {largest.use_cases[0]} cost less in staff time per piece of work "
                "with AI?",
                tool="compare_to_holdout",
                inputs={"use_case": largest.use_cases[0], "measure": "staff_cost_per_piece"},
            )
        )
    return steps


def _weak_evidence(facts: ResultFacts) -> list[NextStep]:
    weak = facts.weakest_evidence in (EvidenceGrade.ESTIMATED, EvidenceGrade.ASSUMED)
    if not (facts.small_sample or weak):
        return []
    steps = []
    if facts.result_id:
        steps.append(
            NextStep(
                question="How was this number produced?",
                tool="trace_result",
                inputs={"result_id": facts.result_id},
            )
        )
    if facts.main_metric:
        steps.append(
            NextStep(
                question="What exactly does this measure, and what data would firm it up?",
                tool="get_metric_definition",
                inputs={"name": facts.main_metric},
            )
        )
    steps.append(
        NextStep(
            question="How current is the data behind it?", tool="check_data_freshness", inputs={}
        )
    )
    return steps


def _general_follow_ups(facts: ResultFacts) -> list[NextStep]:
    """Two general follow-ups for each service, used when the rules give fewer than two."""
    period = facts.period
    by_service = {
        "summarize_spend": [
            NextStep(
                question="How has this spend moved month by month?",
                tool="get_spend_trend",
                inputs={},
            ),
            NextStep(
                question="What is the AI spend getting us?", tool="quantify_value", inputs={}
            ),
        ],
        "get_spend_trend": [
            NextStep(
                question="Where did the money go in this period?",
                tool="summarize_spend",
                inputs=_with_period({"group_by": "service"}, period),
            ),
            NextStep(
                question="What is the AI spend getting us?", tool="quantify_value", inputs={}
            ),
        ],
        "check_data_freshness": [
            NextStep(question="Where is our AI money going?", tool="summarize_spend", inputs={}),
            NextStep(
                question="How is AI spend moving month by month?",
                tool="get_spend_trend",
                inputs={},
            ),
        ],
        "compare_to_holdout": [
            NextStep(
                question="What is that difference worth in dollars?",
                tool="quantify_value",
                inputs={},
            ),
            NextStep(
                question="Are the savings showing up in the budget?",
                tool="compare_value_created_to_captured",
                inputs={},
            ),
        ],
        "quantify_value": [
            NextStep(
                question="Are the savings showing up in the budget?",
                tool="compare_value_created_to_captured",
                inputs={},
            ),
            NextStep(
                question="What do we spend on each use case?",
                tool="summarize_spend",
                inputs={"group_by": "use_case", "period": "since launch"},
            ),
        ],
        "compare_value_created_to_captured": [
            NextStep(
                question="Which use cases pay for themselves?", tool="quantify_value", inputs={}
            ),
            NextStep(
                question="What do we spend on AI by team?",
                tool="summarize_spend",
                inputs={"group_by": "division", "period": "since launch"},
            ),
        ],
    }
    reference = [
        NextStep(question="Where is our AI money going?", tool="summarize_spend", inputs={}),
        NextStep(question="Is AI actually paying for itself?", tool="quantify_value", inputs={}),
    ]
    return by_service.get(facts.service, reference)


def next_steps_for(facts: ResultFacts, threshold: float | None = None) -> list[NextStep]:
    """Two or three follow-ups for a result, by the rules above."""
    threshold = spend_rise_threshold() if threshold is None else threshold
    candidates = (
        _choose_a_name(facts)
        + _spend_rose(facts, threshold)
        + _value_measured(facts)
        + _value_gap(facts)
        + _weak_evidence(facts)
    )
    if len(_distinct(candidates)) < MINIMUM_STEPS:
        candidates += _general_follow_ups(facts)
    return _distinct(candidates)[:MAXIMUM_STEPS]


def _distinct(steps: list[NextStep]) -> list[NextStep]:
    """The steps without repeats of the same tool and inputs, in order."""
    seen: set[str] = set()
    distinct = []
    for step in steps:
        key = step.tool + repr(sorted(step.inputs.items()))
        if key not in seen:
            seen.add(key)
            distinct.append(step)
    return distinct


# Every tool a rule can suggest; a test checks each one exists on the server.
TOOLS_SUGGESTED = frozenset(
    {
        "summarize_spend",
        "get_spend_trend",
        "quantify_value",
        "compare_value_created_to_captured",
        "compare_to_holdout",
        "trace_result",
        "get_metric_definition",
        "check_data_freshness",
    }
)
