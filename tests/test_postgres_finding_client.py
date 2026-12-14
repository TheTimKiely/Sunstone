"""`sunstone finding ask` against the example company's database, with a stand-in for the Claude
API, so the whole round trip runs without an API key: the sample request's queries, what the
model is sent, and how a finding that breaks a rule is sent back and then refused.

Set SUNSTONE_TEST_DATABASE_URL to run these.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("anthropic")
from company_database import company_database_with_read_only_role  # noqa: E402
from stand_in_claude import StandInClaudeClient  # noqa: E402

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.finding_client import (  # noqa: E402
    ask_for_finding,
    load_finding_request,
    run_request_queries,
)
from sunstone.structured_answers import MAXIMUM_ATTEMPTS, AnswerRefusedError  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

SAMPLE_REQUEST = load_finding_request(
    REPO_ROOT / "docs" / "examples" / "finding_request_cheaper_model.toml"
)


@pytest.fixture(scope="module")
def company_settings(tmp_path_factory: pytest.TempPathFactory):
    with company_database_with_read_only_role(tmp_path_factory.mktemp("finding")) as settings:
        yield settings


@pytest.fixture(scope="module")
def sample_results(company_settings):
    return run_request_queries(SAMPLE_REQUEST, company_settings.mcp_database_url)


def a_finding(usage_cost: str, large_model_tasks: int, small_model_tasks: int) -> dict:
    return {
        "question": SAMPLE_REQUEST.question.strip(),
        "data_can_answer": False,
        "why_or_why_not": "The notes on fact_ai_usage say the model is chosen at random and "
        "cannot show whether it affects quality.",
        "answer": "The small model costs far less per token; whether quality holds cannot be "
        "told from this data.",
        "figures": [
            {
                "label": "Coding assistant usage cost on the large model",
                "value": usage_cost,
                "unit": "USD",
                "cost_type": "ai_tool_usage_cost",
                "record_count": 100,
                "evidence": "observed",
                "query_name": "usage_cost_by_tool_and_model",
                "calculation": None,
                "assumptions": [],
            }
        ],
        "comparisons": [
            {
                "measure": "rework rate",
                "query_name": "rework_by_models_used",
                "first_group": "Large model",
                "first_group_records": large_model_tasks,
                "second_group": "Small model",
                "second_group_records": small_model_tasks,
                "assignment": "random",
                "claims_an_effect": False,
                "is_conclusive": False,
                "conclusion": "A difference only; the data cannot show a model effect.",
            }
        ],
        "rows_left_out": "Rework rows, as the notes on fact_task ask.",
        "confidence": "medium",
        "what_would_settle_it": "Real usage logs where the model can affect the work.",
    }


def value_in(results, query_name: str, column: str, **where) -> object:
    """One cell of a query's results, from the row whose columns match where."""
    row = next(
        row
        for row in results[query_name].rows
        if all(row[name] == value for name, value in where.items())
    )
    return row[column]


def test_the_sample_request_runs_as_the_read_only_role(sample_results):
    usage = sample_results["usage_cost_by_tool_and_model"]
    rework = sample_results["rework_by_models_used"]

    assert {row["model_id"] for row in usage.rows} == {"Large model", "Small model"}
    assert {row["models_used"] for row in rework.rows} == {
        "Both models",
        "Large model",
        "Small model",
    }
    assert "chosen at random" in usage.table_descriptions["sunstone.fact_ai_usage"]


def test_an_invented_number_is_sent_back_and_the_corrected_finding_accepted(
    company_settings, sample_results
):
    usage_cost = str(
        value_in(
            sample_results,
            "usage_cost_by_tool_and_model",
            "usage_cost",
            ai_tool="Coding assistant",
            model_id="Large model",
        )
    )
    large = value_in(
        sample_results, "rework_by_models_used", "original_tasks", models_used="Large model"
    )
    small = value_in(
        sample_results, "rework_by_models_used", "original_tasks", models_used="Small model"
    )
    claude = StandInClaudeClient(
        [a_finding("123456.78", large, small), a_finding(usage_cost, large, small)]
    )

    accepted = ask_for_finding(SAMPLE_REQUEST, company_settings, claude_client=claude)

    assert str(accepted.figures[0].value) == usage_cost
    assert len(claude.requests) == 2
    first_request = claude.requests[0]
    assert first_request["output_config"]["format"]["type"] == "json_schema"
    sent_evidence = first_request["messages"][0]["content"][0]["text"]
    assert "chosen at random" in sent_evidence  # the notes on the tables read
    assert "usage_cost_per_million_tokens" in sent_evidence  # the query's SQL and columns
    correction = claude.requests[1]["messages"][-1]["content"]
    assert "123456.78 is not in the results of usage_cost_by_tool_and_model" in correction


def test_a_finding_that_keeps_breaking_a_rule_is_refused(company_settings, sample_results):
    large = value_in(
        sample_results, "rework_by_models_used", "original_tasks", models_used="Large model"
    )
    overreaching = a_finding("123456.78", large, 19)
    overreaching["comparisons"][0]["is_conclusive"] = True  # with a group of 19 records
    claude = StandInClaudeClient([overreaching])

    with pytest.raises(AnswerRefusedError, match="too few to tell"):
        ask_for_finding(SAMPLE_REQUEST, company_settings, claude_client=claude)

    assert len(claude.requests) == MAXIMUM_ATTEMPTS
