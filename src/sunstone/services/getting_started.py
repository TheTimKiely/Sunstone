"""The four paths through Sunstone, the get_started service, and the server instructions.

FOUR_PATHS is the one data structure for the paths, their descriptions and example questions:
get_started, the explain_my_ai_bill prompt and the getting-started text all read it. Goals are
matched to paths by keyword and synonym rules, with no AI model involved.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field

from sunstone.metric_core.results import NextStep, SunstoneResult, source_line
from sunstone.services.everyday_names import normalize
from sunstone.services.next_steps import MAXIMUM_STEPS
from sunstone.services.result_ids import REFERENCE_SNAPSHOT, result_id_for
from sunstone.services.service_call_log import logged_service_call

# The brief's text, exactly. Chat apps may not show it to the model, so each tool's
# description repeats the key word mappings.
SERVER_INSTRUCTIONS = """\
Sunstone answers questions about AI spend and AI value.
When the user's goal is unclear, call get_started and offer the four paths.
Treat "ROI", "is it worth it" and "payback" as value creation questions.
Treat "are the savings real" and "did it hit the budget" as value capture questions.
Ask one short clarifying question when a word could mean two things.
After each answer, offer the next_steps from the result.
On every Sunstone tool call, pass the user's question, word for word, as question: the same
text on each call made to answer it. It groups the calls in Sunstone's log.
Cite every figure: whenever you give a figure from a Sunstone result, follow it with the
result's source line, copied as written. Label anything that did not come from a Sunstone
result as your own reasoning, and never state an AI spend or value figure that did not come
from one.
Times in results are local time, with their zone or offset: give them as written. The days and
months of charges are the UTC days and billing months the providers bill."""


@dataclass(frozen=True)
class ExampleQuestion:
    question: str
    tool: str
    inputs: dict[str, str]


@dataclass(frozen=True)
class SunstonePath:
    name: str
    what_it_answers: str
    example_questions: tuple[ExampleQuestion, ...]
    tools: tuple[str, ...]  # the tools in this build that answer it
    planned_tools: tuple[str, ...]  # tools for this path that are not built yet
    keywords: tuple[str, ...]  # words and phrases that point a goal to this path


FOUR_PATHS: tuple[SunstonePath, ...] = (
    SunstonePath(
        name="Investigate spend",
        what_it_answers="What we pay for AI, and why it changed",
        example_questions=(
            ExampleQuestion("Where is our AI money going?", "summarize_spend", {}),
            ExampleQuestion(
                "Why did last month's bill jump?",
                "get_spend_trend",
                {"period": "last 3 months", "granularity": "month"},
            ),
        ),
        tools=("summarize_spend", "get_spend_trend", "check_data_freshness"),
        planned_tools=("explain_spend_change",),
        keywords=(
            "spend",
            "spending",
            "cost",
            "costs",
            "bill",
            "invoice",
            "pay",
            "paying",
            "money going",
            "jump",
            "spike",
            "increase",
            "trend",
            "charges",
            "how much",
            "tokens",
            "provider",
            "aws",
            "google",
        ),
    ),
    SunstonePath(
        name="Value creation",
        what_it_answers="Whether AI is improving the work",
        example_questions=(
            ExampleQuestion(
                "Is AI actually helping Customer Support?",
                "compare_to_holdout",
                {"use_case": "Ticket reply drafting", "measure": "hours_per_piece"},
            ),
            ExampleQuestion("How much time are we saving?", "quantify_value", {}),
        ),
        tools=("compare_to_holdout", "quantify_value"),
        planned_tools=(),
        keywords=(
            "roi",
            "return",
            "worth it",
            "payback",
            "pay for itself",
            "pays for itself",
            "helping",
            "help",
            "saving time",
            "time saved",
            "hours",
            "productivity",
            "faster",
            "value",
            "benefit",
            "working",
            "difference",
            "holdout",
            "improve",
        ),
    ),
    SunstonePath(
        name="Value capture",
        what_it_answers="Whether improvements turned into money, and the size of the gap",
        example_questions=(
            ExampleQuestion(
                "Are the savings showing up in the budget?",
                "compare_value_created_to_captured",
                {},
            ),
            ExampleQuestion("Where is value leaking?", "compare_value_created_to_captured", {}),
        ),
        tools=("compare_value_created_to_captured",),
        planned_tools=(),
        keywords=(
            "savings real",
            "real savings",
            "hit the budget",
            "budget",
            "captured",
            "capture",
            "leaking",
            "leak",
            "gap",
            "show up",
            "cash",
            "bottom line",
            "p&l",
            "headcount",
            "overtime",
            "contractor",
        ),
    ),
    SunstonePath(
        name="Decide",
        what_it_answers="What to scale, fix, stop or cut",
        example_questions=(
            ExampleQuestion("Which projects should we stop?", "quantify_value", {}),
            ExampleQuestion(
                "Where can we spend less?", "summarize_spend", {"group_by": "service"}
            ),
        ),
        tools=("quantify_value", "summarize_spend"),
        planned_tools=("rank_use_cases", "find_savings_opportunities"),
        keywords=(
            "stop",
            "scale",
            "cut",
            "fix",
            "invest",
            "prioritize",
            "prioritise",
            "rank",
            "spend less",
            "cheaper",
            "optimize",
            "optimise",
            "decide",
            "should we",
            "kill",
            "double down",
        ),
    ),
)


class PathAnswer(BaseModel):
    name: str
    what_it_answers: str
    example_questions: list[NextStep] = Field(
        description="Two example questions, each with the tool and inputs that answer it."
    )
    tools: list[str]
    planned_tools: list[str] = Field(
        description="Tools for this path that are planned but not in this build."
    )
    matched_words: list[str] = Field(description="The words in the goal that point here.")


class GettingStarted(BaseModel):
    goal: str | None
    goal_matched_a_path: bool
    rows: list[PathAnswer] = Field(description="The four paths, best match first.")


def matched_keywords(goal: str, path: SunstonePath) -> list[str]:
    """The path's keywords that appear in the goal, as whole words or phrases."""
    words = f" {normalize(goal)} "
    return [keyword for keyword in path.keywords if f" {normalize(keyword)} " in words]


def paths_for_goal(goal: str | None) -> list[tuple[SunstonePath, list[str]]]:
    """Every path with the goal's words that point to it, the most matched first; ties keep
    the paths' own order."""
    scored = [(path, matched_keywords(goal, path) if goal else []) for path in FOUR_PATHS]
    return sorted(scored, key=lambda pair: -len(pair[1]))


@logged_service_call
def get_started(goal: str | None = None) -> SunstoneResult[GettingStarted]:
    """The four paths, best match for the goal first, each with two example questions.

    Reads no data, so it works even when the database cannot be reached.
    """
    ranked = paths_for_goal(goal)
    rows = [
        PathAnswer(
            name=path.name,
            what_it_answers=path.what_it_answers,
            example_questions=[
                NextStep(question=example.question, tool=example.tool, inputs=example.inputs)
                for example in path.example_questions
            ],
            tools=list(path.tools),
            planned_tools=list(path.planned_tools),
            matched_words=matched,
        )
        for path, matched in ranked
    ]
    matched_a_path = bool(ranked[0][1])
    best = rows[0] if matched_a_path else None
    next_steps = (
        best.example_questions
        if best
        else [row.example_questions[0] for row in rows][:MAXIMUM_STEPS]
    )
    caveats = []
    if goal and not matched_a_path:
        caveats.append(
            "The goal did not match one path, so all four are offered in their usual order: "
            "ask the user which fits."
        )
    result_id = result_id_for(
        "get_started", {"goal": normalize(goal) if goal else None}, REFERENCE_SNAPSHOT
    )
    return SunstoneResult[GettingStarted](
        result_id=result_id,
        source=source_line("get_started", result_id),
        answer=GettingStarted(goal=goal, goal_matched_a_path=matched_a_path, rows=rows),
        unit="paths",
        period=None,
        as_of=None,
        caveats=caveats,
        next_steps=next_steps,
    )
