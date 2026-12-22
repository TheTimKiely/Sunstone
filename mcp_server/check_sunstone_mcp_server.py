"""Exercise the Sunstone MCP server the way an AI client would.

This is the other half of MCP: a client. It starts the server as a subprocess,
talks to it over stdio (exactly as the Claude desktop app does), and walks
through each feature: list and call tools, read the resource, fetch the prompt,
and confirm the guardrails refuse a write.

    python mcp_server/check_sunstone_mcp_server.py                 # uses the sample database
    python mcp_server/check_sunstone_mcp_server.py C:\\path\\to\\sunstone.duckdb

Run create_sample_focus_database.py first if you use the sample database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

SERVER_FOLDER = Path(__file__).resolve().parent
SERVER_SCRIPT_PATH = SERVER_FOLDER / "sunstone_mcp_server.py"
SAMPLE_DATABASE_PATH = SERVER_FOLDER / "sample_data" / "sunstone_sample.duckdb"

logger = logging.getLogger("sunstone.mcp_check")


def describe_tool_result(result) -> str:
    """Short, readable summary of a tool result for the console."""
    if result.is_error:
        return "ERROR -> " + " ".join(
            block.text for block in result.content if hasattr(block, "text")
        )
    payload = result.structured_content or json.loads(result.content[0].text)
    if "rows" in payload:
        preview = json.dumps(payload["rows"][:5], default=str)
        return f"{payload['row_count']} rows (truncated: {payload['was_truncated']}); first rows: {preview}"
    return json.dumps(payload, default=str)[:400]


async def check_server(database_path: Path) -> None:
    server_parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT_PATH)],
        env={
            **os.environ,
            "SUNSTONE_DUCKDB_PATH": str(database_path),
            "SUNSTONE_SHOW_TRACEBACKS": "true",
        },
    )
    logger.info("Starting %s over stdio against %s", SERVER_SCRIPT_PATH, database_path)

    async with Client(server_parameters) as client:
        tools = await client.list_tools()
        logger.info("Tools offered: %s", [tool.name for tool in tools.tools])

        resources = await client.list_resources()
        logger.info(
            "Resources offered: %s", [str(resource.uri) for resource in resources.resources]
        )
        guide = await client.read_resource("sunstone://guides/focus-columns")
        logger.info("Read FOCUS column guide: %d characters", len(guide.contents[0].text))

        # prompts = await client.list_prompts()
        # logger.info("Prompts offered: %s", [prompt.name for prompt in prompts.prompts])
        # prompt = await client.get_prompt(
        #     "investigate_cost_change", {"service_name": "Amazon Bedrock", "change_date": "2026-11-23"}
        # )
        # logger.info("Prompt text begins: %s", prompt.messages[0].content.text[:90])

        # result = await client.call_tool("list_cost_tables", {})
        # logger.info("list_cost_tables -> %s", describe_tool_result(result)[:300])
        #
        # last_two_weeks_start = (dt.date.today() - dt.timedelta(days=14)).isoformat()
        # result = await client.call_tool(
        #     "get_daily_cost_by_service",
        #     {"start_date": last_two_weeks_start, "end_date": dt.date.today().isoformat(),
        #      "service_name": "Amazon Bedrock"},
        # )
        # logger.info("get_daily_cost_by_service (Amazon Bedrock) -> %s", describe_tool_result(result))
        #
        # result = await client.call_tool(
        #     "run_read_only_query",
        #     {"sql": "SELECT ServiceName, round(sum(EffectiveCost), 2) AS effective_cost "
        #             "FROM focus_costs GROUP BY ServiceName ORDER BY effective_cost DESC"},
        # )
        # logger.info("run_read_only_query (cost by service) -> %s", describe_tool_result(result))
        #
        # for refused_sql in ("DELETE FROM focus_costs", "SELECT * FROM read_csv('C:/Windows/win.ini')",
        #                     "SELECT 1; SELECT 2"):
        #     result = await client.call_tool("run_read_only_query", {"sql": refused_sql})
        #     logger.info("Guardrail check %r -> refused: %s | %s", refused_sql, result.is_error,
        #                 describe_tool_result(result)[:160])


if __name__ == "__main__":
    SAMPLE_DATABASE_PATH = r"C:\code\FinOps\Sunstone\mcp_server\sample_data\sunstone_sample.duckdb"
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    chosen_database_path = (
        Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else SAMPLE_DATABASE_PATH
    )
    asyncio.run(check_server(chosen_database_path))
