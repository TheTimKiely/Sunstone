"""The finding ontology's rules, and the checks on where a finding's numbers come from.

These need no database and no Claude API. The client is tested against PostgreSQL, with a
stand-in for the Claude API, in tests/test_postgres_finding_client.py.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from sunstone.config import REPO_ROOT
from sunstone.finding_client import (
    FindingRequest,
    appears_in,
    load_finding_request,
    numbers_not_in_the_results,
)
from sunstone.finding_ontology import Comparison, Figure, Finding
from sunstone.read_only_query import ReadOnlyQueryResult

SAMPLE_REQUEST_PATH = REPO_ROOT / "docs" / "examples" / "finding_request_cheaper_model.toml"


def figure(**fields) -> dict:
    """A valid observed money figure, with any field replaced."""
    return {
        "label": "Large model usage cost, Coding assistant",
        "value": "1234.56",
        "unit": "USD",
        "cost_type": "ai_tool_usage_cost",
        "record_count": 536,
        "evidence": "observed",
        "query_name": "usage_cost_by_tool_and_model",
        **fields,
    }


def comparison(**fields) -> dict:
    """A valid, inconclusive comparison of rework rates, with any field replaced."""
    return {
        "measure": "rework rate",
        "query_name": "rework_by_models_used",
        "first_group": "Large model",
        "first_group_records": 40,
        "second_group": "Small model",
        "second_group_records": 45,
        "assignment": "random",
        "claims_an_effect": False,
        "is_conclusive": False,
        "conclusion": "The rates are close; this data cannot show a model effect.",
        **fields,
    }


def finding(**fields) -> dict:
    return {
        "question": "Could we use the small model?",
        "data_can_answer": True,
        "why_or_why_not": "The usage table records each request's model and cost.",
        "answer": "The small model costs less per token.",
        "figures": [figure()],
        "comparisons": [],
        "rows_left_out": "None.",
        "confidence": "medium",
        "what_would_settle_it": "A trial with real tasks.",
        **fields,
    }


def query_result(rows: list[dict]) -> ReadOnlyQueryResult:
    return ReadOnlyQueryResult(
        columns=list(rows[0]),
        rows=rows,
        was_truncated=False,
        source_tables=["sunstone.fact_ai_usage"],
        table_descriptions={},
        duration_seconds=0.0,
    )


def test_a_finding_that_follows_every_rule_is_accepted():
    accepted = Finding.model_validate(finding(comparisons=[comparison()]))

    assert accepted.figures[0].value == Decimal("1234.56")


@pytest.mark.parametrize(
    "broken_figure,rule",
    [
        (figure(cost_type=None), "must say which cost type"),
        (figure(unit="tokens"), "unit must be a currency code"),
        (figure(evidence="calculated"), "calculated, so it must say how"),
        (figure(evidence="modeled"), "modeled, so it must list its assumptions"),
        (figure(cost_type="cost"), "Input should be"),  # not one of the allowed cost types
    ],
)
def test_figure_rules(broken_figure, rule):
    with pytest.raises(ValidationError, match=rule):
        Figure.model_validate(broken_figure)


def test_an_effect_needs_groups_assigned_at_random():
    with pytest.raises(ValidationError, match="not assigned at random"):
        Comparison.model_validate(comparison(assignment="not_random", claims_an_effect=True))


def test_a_small_group_is_too_few_to_tell():
    with pytest.raises(ValidationError, match="under 30: call it too few to tell"):
        Comparison.model_validate(comparison(second_group_records=19, is_conclusive=True))


def test_a_finding_the_data_cannot_answer_draws_no_conclusion():
    with pytest.raises(ValidationError, match="calls these comparisons conclusive or causal"):
        Finding.model_validate(
            finding(data_can_answer=False, comparisons=[comparison(is_conclusive=True)])
        )


def test_the_sample_request_file_is_well_formed():
    request = load_finding_request(SAMPLE_REQUEST_PATH)

    assert [query.name for query in request.queries] == [
        "usage_cost_by_tool_and_model",
        "rework_by_models_used",
    ]


def test_query_names_must_be_unique():
    query = {"name": "usage", "purpose": "p", "sql": "SELECT 1"}

    with pytest.raises(ValidationError, match="repeated: usage"):
        FindingRequest.model_validate({"question": "q", "queries": [query, query]})


def test_a_number_may_be_rounded_but_not_invented():
    result = query_result([{"ai_tool": "Coding assistant", "usage_cost": Decimal("1234.5678")}])

    assert appears_in(Decimal("1234.57"), result)
    assert appears_in(Decimal("1234.5678"), result)
    assert not appears_in(Decimal("1300"), result)


def test_numbers_not_in_the_results_are_reported():
    results = {"usage_cost_by_tool_and_model": query_result([{"usage_cost": Decimal("10.00")}])}
    checked = Finding.model_validate(
        finding(
            figures=[
                figure(value="10.00"),
                figure(label="Invented", value="99.99"),
                figure(label="Wrong query", query_name="no_such_query"),
                figure(label="Calculated", value="5", evidence="calculated", calculation="10 / 2"),
            ]
        )
    )

    problems = numbers_not_in_the_results(checked, results)

    assert len(problems) == 2
    assert "'Invented' is observed, but 99.99 is not in the results" in problems[0]
    assert "names query 'no_such_query'" in problems[1]


def test_the_ontology_becomes_a_schema_the_claude_api_accepts():
    anthropic = pytest.importorskip("anthropic")

    schema = anthropic.transform_schema(Finding)

    assert set(schema["required"]) >= {"question", "data_can_answer", "figures", "confidence"}
    assert schema["$defs"]["CostType"]["enum"][-1] == "ai_tool_usage_cost"
