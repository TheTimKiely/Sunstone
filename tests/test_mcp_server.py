"""The MCP server's pieces that need no database: what it offers, and how results are sent.

The tools themselves run against PostgreSQL in tests/test_postgres_mcp_server.py.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from decimal import Decimal

import pytest

pytest.importorskip("mcp")
from mcp import Client  # noqa: E402 - needs the optional mcp dependency checked above

from sunstone.answer_rules import SHOW_YOUR_WORK_RULES  # noqa: E402
from sunstone.config import REPO_ROOT, Settings  # noqa: E402
from sunstone.json_values import to_json_value  # noqa: E402
from sunstone.mcp_server import (  # noqa: E402
    GLOSSARY_URI,
    create_server,
    describe_connection,
    select_charges,
    server_instructions,
)

EXPECTED_TOOLS = [
    "allocation_coverage",
    "daily_cost_by_service",
    "describe_sunstone_table",
    "list_sunstone_tables",
    "provenance_trail",
    "run_read_only_query",
    "usage_cost_by_service",
]


def offline_server():
    """A server whose database is never reached: the tests below only list what it offers."""
    settings = Settings(
        database_url="tests-never-use-the-real-database", sql_dir=REPO_ROOT / "sql"
    )
    return create_server(settings)


def test_server_offers_its_tools_glossary_and_prompt_all_read_only():
    async def list_everything():
        async with Client(offline_server()) as client:
            return (
                await client.list_tools(),
                await client.list_resources(),
                await client.list_prompts(),
                await client.read_resource(GLOSSARY_URI),
            )

    tools, resources, prompts, glossary = asyncio.run(list_everything())

    assert sorted(tool.name for tool in tools.tools) == EXPECTED_TOOLS
    assert all(tool.annotations.read_only_hint for tool in tools.tools)
    assert [str(resource.uri) for resource in resources.resources] == [GLOSSARY_URI]
    assert sorted(prompt.name for prompt in prompts.prompts) == [
        "answer_open_question",
        "investigate_cost_change",
    ]
    glossary_text = (REPO_ROOT / "docs" / "glossary.md").read_text(encoding="utf-8")
    assert glossary.contents[0].text == glossary_text


def test_billing_period_must_be_a_month():
    async def call_with_a_day():
        async with Client(offline_server()) as client:
            return await client.call_tool(
                "daily_cost_by_service", {"billing_period": "2026-11-05"}
            )

    result = asyncio.run(call_with_a_day())

    assert result.is_error


def test_run_read_only_query_explains_the_missing_read_only_role():
    async def query_without_the_role():
        async with Client(offline_server()) as client:
            return await client.call_tool("run_read_only_query", {"sql": "SELECT 1"})

    result = asyncio.run(query_without_the_role())

    assert result.is_error
    assert "SUNSTONE_MCP_DATABASE_URL is missing" in result.content[0].text


def test_amounts_are_sent_as_exact_text_and_times_in_utc():
    new_york = dt.timezone(dt.timedelta(hours=-5))
    event_id = uuid.uuid4()
    value = {
        "Billed cost": Decimal("0.0123456789012345678"),
        "Effective cost": Decimal("1E+2"),
        "charge_period_start": dt.datetime(2026, 11, 13, 23, 30, tzinfo=new_york),
        "billing_period_start": dt.date(2026, 11, 1),
        "tags": {"division": "DIV-SUPPORT", "ids": (event_id,)},
    }

    assert to_json_value(value) == {
        "Billed cost": "0.0123456789012345678",
        "Effective cost": "100",
        "charge_period_start": "2026-11-14T04:30:00Z",
        "billing_period_start": "2026-11-01",
        "tags": {"division": "DIV-SUPPORT", "ids": [str(event_id)]},
    }


def test_an_unknown_type_is_refused_rather_than_guessed():
    with pytest.raises(TypeError, match="Cannot send a bytes"):
        to_json_value(b"\x00")


def test_connection_is_described_without_its_password():
    described = describe_connection("postgresql://reader:secret@db.example:5433/sunstone")

    assert described == "reader@db.example:5433/sunstone"
    assert "secret" not in described
    assert describe_connection(None) == "not set"


def test_select_charges_by_service_and_ai_services():
    charges = [
        {"service_name": "Amazon Bedrock", "service_category": "Other"},
        {"service_name": "Amazon S3", "service_category": "Storage"},
        {"service_name": "Vertex AI", "service_category": None},
    ]

    assert select_charges(charges, None, False) == charges
    assert select_charges(charges, "Amazon S3", False) == [charges[1]]
    assert select_charges(charges, None, True) == [charges[0], charges[2]]
    assert select_charges(charges, "Amazon S3", True) == []


def test_the_show_your_work_rules_reach_the_model_in_instructions_and_prompts():
    async def read_prompts():
        async with Client(offline_server()) as client:
            return (
                await client.get_prompt(
                    "answer_open_question", {"question": "Could we use a cheaper model?"}
                ),
                await client.get_prompt(
                    "investigate_cost_change",
                    {
                        "service_name": "Vertex AI",
                        "billing_period": "2026-11",
                        "change_date": "2026-11-02",
                    },
                ),
            )

    open_question, cost_change = asyncio.run(read_prompts())

    assert SHOW_YOUR_WORK_RULES in server_instructions()
    open_question_text = open_question.messages[0].content.text
    assert "Could we use a cheaper model?" in open_question_text
    assert SHOW_YOUR_WORK_RULES in open_question_text
    assert SHOW_YOUR_WORK_RULES in cost_change.messages[0].content.text
