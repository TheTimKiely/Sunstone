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
