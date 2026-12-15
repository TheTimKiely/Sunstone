"""The FastMCP server, through FastMCP's in-memory client: every tool returns the response
envelope with next_steps, the resources and prompt are served, the instructions are set, and
errors reach the client as short, clear messages."""

import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY

from sunstone.adapters.mcp_http_server import LOG_FILE_HINT, create_server
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.services.fixed_answers import SHOW_AS_WRITTEN
from sunstone.services.getting_started import SERVER_INSTRUCTIONS
from sunstone.services.next_steps import TOOLS_SUGGESTED

pytestmark = pytest.mark.anyio

TOOLS = {
    "get_started",
    "summarize_spend",
    "get_spend_trend",
    "compare_to_holdout",
    "quantify_value",
    "compare_value_created_to_captured",
    "check_data_freshness",
    "trace_result",
    "get_metric_definition",
    "get_reference_document",
}
ENVELOPE_FIELDS = {
    "result_id",
    "answer",
    "unit",
    "period",
    "as_of",
    "cost_basis",
    "evidence_grade",
    "value_status",
    "assumptions",
    "caveats",
    "next_steps",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="module")
def data():
    return InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY)


@pytest.fixture(scope="module")
def server(data):
    return create_server(data)


async def call(server, tool, arguments=None):
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments or {})
    return result.structured_content


async def test_the_instructions_are_set(server):
    async with Client(server) as client:
        assert client.instructions == SERVER_INSTRUCTIONS
        assert "source line" in client.instructions


async def test_every_tool_in_scope_is_listed_and_read_only(server):
    async with Client(server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    assert set(tools) == TOOLS
    assert TOOLS_SUGGESTED <= set(tools)
    for tool in tools.values():
        assert tool.annotations.read_only_hint is True
        assert tool.output_schema is not None


async def test_closed_choices_are_fixed_option_lists(server):
    async with Client(server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    spend_inputs = json.dumps(tools["summarize_spend"].input_schema)
    assert '"ListCost", "ContractedCost", "BilledCost", "EffectiveCost"' in spend_inputs
    assert '"model"' in spend_inputs
    assert '"day", "week", "month"' in json.dumps(tools["get_spend_trend"].input_schema)
    assert "is it worth it" in tools["quantify_value"].description


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_started", {"goal": "is it worth it?"}),
        ("summarize_spend", {"period": "since launch", "group_by": "use_case"}),
        ("get_spend_trend", {"period": "since launch", "granularity": "month"}),
        ("compare_to_holdout", {"use_case": "code review", "measure": "staff_cost_per_piece"}),
        ("compare_to_holdout", {"use_case": "support"}),
        ("quantify_value", {}),
        ("compare_value_created_to_captured", {}),
        ("check_data_freshness", {}),
        ("get_metric_definition", {"name": "capture rate"}),
        ("get_reference_document", {"uri": "sunstone://glossary"}),
    ],
)
async def test_every_tool_returns_the_envelope_with_next_steps(server, tool, arguments):
    result = await call(server, tool, arguments)

    assert ENVELOPE_FIELDS <= set(result)
    assert result["result_id"].startswith(tool + "~")
    assert 2 <= len(result["next_steps"]) <= 3
    for step in result["next_steps"]:
        assert step["tool"] in TOOLS and step["question"]
    assert result["source"].startswith(f"Source: Sunstone {tool}, result {result['result_id']}")


async def test_trace_result_follows_another_tools_result_id(server):
    spend = await call(server, "summarize_spend", {"period": "since launch"})

    lineage = await call(server, "trace_result", {"result_id": spend["result_id"]})

    assert lineage["answer"]["service"] == "summarize_spend"
    assert lineage["answer"]["data_unchanged_since"] is True
    assert lineage["answer"]["rows"]
    assert 2 <= len(lineage["next_steps"]) <= 3


async def test_get_started_offers_the_four_paths(server):
    result = await call(server, "get_started")

    assert [row["name"] for row in result["answer"]["rows"]] == [
        "Investigate spend",
        "Value creation",
        "Value capture",
        "Decide",
    ]


async def test_an_input_error_says_what_was_wrong_and_gives_an_example(server):
    async with Client(server) as client:
        with pytest.raises(ToolError, match="Try one of: 'last month'"):
            await client.call_tool("summarize_spend", {"period": "whenever"})
        with pytest.raises(ToolError, match="providers bill AI per service"):
            await client.call_tool("summarize_spend", {"group_by": "model"})


async def test_an_unexpected_error_is_logged_and_reported_briefly(data, caplog):
    class BrokenData(InMemorySunstoneData):
        def charges(self):
            raise RuntimeError("connection to the database failed: secret detail")

    broken = BrokenData(**{name: getattr(data, name) for name in data.__dataclass_fields__})

    async with Client(create_server(broken)) as client:
        with pytest.raises(ToolError) as raised:
            await client.call_tool("summarize_spend", {})

    message = str(raised.value)
    assert "unexpected RuntimeError" in message and LOG_FILE_HINT in message
    assert "secret detail" not in message
    assert any(record.exc_info for record in caplog.records)  # the traceback is in the log


async def test_the_resources_are_served(server):
    async with Client(server) as client:
        uris = {str(resource.uri) for resource in await client.list_resources()}
        templates = {template.uri_template for template in await client.list_resource_templates()}
        metrics = json.loads((await client.read_resource("sunstone://metrics"))[0].text)
        lift = json.loads((await client.read_resource("sunstone://metrics/lift"))[0].text)
        dictionary = (await client.read_resource("sunstone://data-dictionary"))[0].text

    assert {"sunstone://metrics", "sunstone://glossary", "sunstone://data-dictionary"} <= uris
    assert "sunstone://metrics/{name}" in templates
    assert all(metric["owner"] and metric["version"] for metric in metrics)
    assert lift["formula"]
    assert "x_Division" in dictionary


async def test_the_prompt_walks_through_a_months_ai_bill(server):
    async with Client(server) as client:
        prompt = await client.get_prompt(
            "explain_my_ai_bill", {"month": "November 2026", "audience": "finance"}
        )

    text = prompt.messages[0].content.text
    assert "summarize_spend" in text and "get_spend_trend" in text
    assert "November 2026" in text and "BilledCost" in text
    assert "source line" in text


@pytest.mark.parametrize("audience", ["team_lead", "Team Lead", "team-lead"])
async def test_the_prompt_takes_team_lead_however_it_is_written(server, audience):
    async with Client(server) as client:
        prompt = await client.get_prompt("explain_my_ai_bill", {"audience": audience})

    text = prompt.messages[0].content.text
    assert "a team lead" in text and "group_by division" in text


async def test_the_prompt_refuses_an_unknown_audience_in_plain_words(server):
    async with Client(server) as client:
        with pytest.raises(Exception) as refused:
            await client.get_prompt("explain_my_ai_bill", {"month": "What", "audience": "can"})

    message = str(refused.value)
    assert "'can'" in message
    assert "executive, finance or team_lead" in message
    assert "validation error" not in message and "json" not in message.lower()


async def test_ask_sunstone_is_offered_with_one_question_input(server):
    async with Client(server) as client:
        prompts = {prompt.name: prompt for prompt in await client.list_prompts()}

    arguments = prompts["ask_sunstone"].arguments
    assert [argument.name for argument in arguments] == ["question"]
    assert arguments[0].required


async def test_ask_sunstone_answers_a_matched_question_itself_to_show_as_written(server):
    async with Client(server) as client:
        prompt = await client.get_prompt(
            "ask_sunstone", {"question": "Are the savings real, and is the data up to date?"}
        )

    text = prompt.messages[0].content.text
    assert text.startswith(SHOW_AS_WRITTEN)
    assert "Source: Sunstone compare_value_created_to_captured" in text
    assert "Source: Sunstone check_data_freshness" in text


async def test_ask_sunstone_lists_what_it_answers_for_a_question_it_cannot_match(server):
    question = "Which of our vendors has the best support contract?"
    async with Client(server) as client:
        prompt = await client.get_prompt("ask_sunstone", {"question": question})

    text = prompt.messages[0].content.text
    assert question in text and "Sunstone answers questions like these" in text


async def test_the_fixed_prompts_take_one_optional_input_each(server):
    async with Client(server) as client:
        prompts = {prompt.name: prompt for prompt in await client.list_prompts()}

    for name, input_name in [
        ("ai_spend_last_month", "month"),
        ("value_created_vs_captured", "team"),
    ]:
        assert [(a.name, a.required) for a in prompts[name].arguments] == [(input_name, False)]


async def test_the_fixed_prompts_give_sunstones_own_answer(server):
    async with Client(server) as client:
        spend = await client.get_prompt("ai_spend_last_month", {"month": "2026-11"})
        captured = await client.get_prompt("value_created_vs_captured", {"team": "Sales"})

    spend_text = spend.messages[0].content.text
    captured_text = captured.messages[0].content.text
    assert spend_text.startswith(SHOW_AS_WRITTEN) and "**AI spend, November 2026**" in spend_text
    assert captured_text.startswith(SHOW_AS_WRITTEN) and "| Sales |" in captured_text
    assert "| Engineering |" not in captured_text


async def test_a_fixed_prompt_refuses_a_month_it_cannot_read_in_plain_words(server):
    async with Client(server) as client:
        with pytest.raises(Exception) as refused:
            await client.get_prompt("ai_spend_last_month", {"month": "whenever"})

    assert "whenever" in str(refused.value) and "last month" in str(refused.value)


async def test_ask_sunstone_refuses_an_empty_question_in_plain_words(server):
    async with Client(server) as client:
        with pytest.raises(Exception) as refused:
            await client.get_prompt("ask_sunstone", {"question": "   "})

    assert "Type the question after the command" in str(refused.value)
