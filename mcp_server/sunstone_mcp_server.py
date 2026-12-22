"""Sunstone MCP server: lets an AI assistant read Sunstone's FOCUS billing data.

MCP (Model Context Protocol) servers offer three kinds of things. This server has
one or more of each, so you can see how they differ:

- Resource (material the client app can attach to a conversation):
    sunstone://guides/focus-columns   plain-English meaning of each FOCUS column
- Tools (actions the model decides to call):
    list_cost_tables                  tables, columns and row counts
    run_read_only_query               one guarded SELECT, any question
    get_daily_cost_by_service         a narrow, domain-shaped tool for daily trends
- Prompt (a saved request template the user picks from a menu):
    investigate_cost_change

Run it over stdio (how the Claude desktop app and MCP Inspector start it):
    python mcp_server/sunstone_mcp_server.py

Settings come from environment variables:
    SUNSTONE_DUCKDB_PATH       full path to the .duckdb file (default: data/sunstone.duckdb)
    SUNSTONE_FOCUS_TABLE       table or view holding FOCUS rows (default: focus_costs)
    SUNSTONE_SHOW_TRACEBACKS   "true" during development: tool errors return the
                               full stack trace to the client as well as the log

stdout carries the MCP protocol messages, so nothing here may print to stdout.
All logging goes to stderr and to files in the logs/ folder.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import logging
import os
import sys
import time
import traceback
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any

import duckdb
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from read_only_cost_database import (
    CostDatabaseSettings,
    QueryRejected,
    ReadOnlyCostDatabase,
    json_size_in_bytes,
)

SERVER_FOLDER = Path(__file__).resolve().parent
PROJECT_ROOT = SERVER_FOLDER.parent
LOG_DIRECTORY = PROJECT_ROOT / "logs"
SERVER_LOG_PATH = LOG_DIRECTORY / "sunstone_mcp_server.log"
TOOL_CALL_EVENT_LOG_PATH = LOG_DIRECTORY / "mcp_tool_calls.jsonl"
FOCUS_COLUMN_GUIDE_PATH = SERVER_FOLDER / "focus_column_guide.md"
TOOL_RESULT_DESTINATION = "MCP client over stdio"

SHOW_TRACEBACKS = os.environ.get("SUNSTONE_SHOW_TRACEBACKS", "true").strip().lower() in {
    "1",
    "true",
    "yes",
}


def configure_logging() -> None:
    """Send logs to stderr (the MCP client keeps these) and to a rotating file.

    This must run before MCPServer is created: the SDK only adds its own handler
    when logging has not been set up yet.
    """
    LOG_DIRECTORY.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stderr_handler = logging.StreamHandler(sys.stderr)
    file_handler = RotatingFileHandler(
        SERVER_LOG_PATH, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for handler in (stderr_handler, file_handler):
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)


def load_cost_database_settings() -> CostDatabaseSettings:
    database_path = (
        Path(os.environ.get("SUNSTONE_DUCKDB_PATH", PROJECT_ROOT / "data" / "sunstone.duckdb"))
        .expanduser()
        .resolve()
    )
    return CostDatabaseSettings(
        database_path=database_path,
        focus_cost_table=os.environ.get("SUNSTONE_FOCUS_TABLE", "focus_costs"),
    )


configure_logging()
logger = logging.getLogger("sunstone.mcp_server")
cost_database = ReadOnlyCostDatabase(load_cost_database_settings())


def append_tool_call_event(event: dict[str, Any]) -> None:
    """One JSON line per tool call: the MCP equivalent of the ingest provenance log."""
    event = {"timestamp_utc": dt.datetime.now(dt.UTC).isoformat(), **event}
    with TOOL_CALL_EVENT_LOG_PATH.open("a", encoding="utf-8") as event_log:
        event_log.write(json.dumps(event, default=str) + "\n")


def record_tool_call(
    tool_function: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Log every call with its source, destination, size and outcome.

    Errors are never swallowed. Every failure is logged with its full traceback.
    A query the guardrails refused, or SQL that DuckDB could not run, goes back to
    the model as a readable error so it can correct its query. Any other error is
    a bug in this server: in development its full traceback is returned as well.
    """

    @functools.wraps(tool_function)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        tool_name = tool_function.__name__
        source = str(cost_database.settings.database_path)
        started = time.perf_counter()
        event: dict[str, Any] = {
            "tool": tool_name,
            "arguments": kwargs,
            "destination": TOOL_RESULT_DESTINATION,
        }
        try:
            output = tool_function(*args, **kwargs)
        except (QueryRejected, duckdb.Error) as error:
            logger.warning(
                "Tool %s could not run the request: %s", tool_name, error, exc_info=SHOW_TRACEBACKS
            )
            append_tool_call_event(
                {
                    **event,
                    "source": source,
                    "outcome": "refused_or_sql_error",
                    "error": f"{type(error).__name__}: {error}",
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
            raise ToolError(f"{type(error).__name__}: {error}") from error
        except Exception as error:
            logger.exception("Tool %s failed with an unexpected error", tool_name)
            append_tool_call_event(
                {
                    **event,
                    "source": source,
                    "outcome": "server_error",
                    "error": f"{type(error).__name__}: {error}",
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
            if SHOW_TRACEBACKS:
                raise ToolError(
                    f"Sunstone server error in {tool_name}:\n{traceback.format_exc()}"
                ) from error
            raise

        source_tables = output.get("source_tables", [])
        result_bytes = json_size_in_bytes(output)
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.info(
            "Tool %s: read %s (tables: %s) -> sent %s rows, %d bytes to %s in %.1f ms",
            tool_name,
            source,
            ", ".join(source_tables) or "none",
            output.get("row_count", "n/a"),
            result_bytes,
            TOOL_RESULT_DESTINATION,
            duration_ms,
        )
        append_tool_call_event(
            {
                **event,
                "source": source,
                "source_tables": source_tables,
                "outcome": "ok",
                "row_count": output.get("row_count"),
                "result_bytes": result_bytes,
                "was_truncated": output.get("was_truncated"),
                "duration_ms": duration_ms,
            }
        )
        return output

    return wrapper


SERVER_INSTRUCTIONS = """\
Sunstone holds cloud billing data for AWS and Google Cloud in FOCUS format (the
FinOps Open Cost and Usage Specification), plus synthetic test data with injected
anomalies, in a DuckDB database. All access is read-only.

Suggested order: call list_cost_tables to see what exists; read the FOCUS column
guide resource when a column's meaning is unclear; use get_daily_cost_by_service
for daily trends; use run_read_only_query for anything else.

In answers, say which cost column you used (EffectiveCost is amortized cost,
BilledCost is what appears on the invoice) and show the SQL behind each number.
"""

server = MCPServer(
    name="sunstone",
    title="Sunstone FinOps",
    version="0.1.0",
    instructions=SERVER_INSTRUCTIONS,
)

READ_ONLY_TOOL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


# ---------------------------------------------------------------- resource


@server.resource(
    "sunstone://guides/focus-columns",
    name="focus_column_guide",
    title="FOCUS column guide",
    description="Plain-English meaning of the FOCUS billing columns Sunstone uses, with common pitfalls.",
    mime_type="text/markdown",
)
def read_focus_column_guide() -> str:
    guide_text = FOCUS_COLUMN_GUIDE_PATH.read_text(encoding="utf-8")
    logger.info(
        "Resource focus_column_guide: read %s -> sent %d bytes to %s",
        FOCUS_COLUMN_GUIDE_PATH,
        len(guide_text.encode("utf-8")),
        TOOL_RESULT_DESTINATION,
    )
    return guide_text


# ---------------------------------------------------------------- tools


@server.tool(title="List cost tables", annotations=READ_ONLY_TOOL)
@record_tool_call
def list_cost_tables() -> dict[str, Any]:
    """List every table and view in the Sunstone cost database with its columns, data types and row count.

    Call this before writing SQL so table and column names are exact.
    """
    tables = cost_database.describe_tables()
    return {
        "database_path": str(cost_database.settings.database_path),
        "focus_cost_table": cost_database.settings.focus_cost_table,
        "tables": tables,
        "table_count": len(tables),
        "source_tables": [table["table_name"] for table in tables],
    }


@server.tool(
    title="Run a read-only SQL query",
    annotations=READ_ONLY_TOOL,
    description=(
        "Run one read-only DuckDB SQL query against Sunstone's billing data and return the rows. "
        "Rules: exactly one SELECT (WITH ... SELECT, DESCRIBE and SHOW also work); DuckDB SQL dialect; "
        f"at most {cost_database.settings.max_rows_returned} rows come back, so aggregate with SUM and "
        "GROUP BY instead of listing raw billing lines; queries are stopped after "
        f"{cost_database.settings.query_time_limit_seconds:.0f} seconds. "
        "Get exact names from list_cost_tables. Use EffectiveCost for amortized cost and BilledCost "
        "for invoiced cost. ChargePeriodStart is the start of the charge period (inclusive)."
    ),
)
@record_tool_call
def run_read_only_query(
    sql: Annotated[str, Field(description="A single DuckDB SELECT statement.")],
) -> dict[str, Any]:
    return cost_database.run_select(sql).as_tool_output()


@server.tool(title="Daily cost by service", annotations=READ_ONLY_TOOL)
@record_tool_call
def get_daily_cost_by_service(
    start_date: Annotated[dt.date, Field(description="First day to include, YYYY-MM-DD.")],
    end_date: Annotated[dt.date, Field(description="Last day to include, YYYY-MM-DD.")],
    service_name: Annotated[
        str | None,
        Field(description="Exact FOCUS ServiceName to filter on, or omit for all services."),
    ] = None,
) -> dict[str, Any]:
    """Daily EffectiveCost and BilledCost per provider and service between two dates, inclusive.

    Prefer this over writing SQL for daily trends and before-and-after comparisons.
    """
    if end_date < start_date:
        raise QueryRejected(f"end_date {end_date} is before start_date {start_date}.")
    focus_cost_table = cost_database.settings.focus_cost_table
    provider_column = cost_database.find_provider_column(focus_cost_table)
    sql = f"""
        SELECT
            CAST(ChargePeriodStart AS DATE)   AS charge_date,
            "{provider_column}"               AS provider,
            ServiceName                       AS service_name,
            round(sum(EffectiveCost), 4)      AS effective_cost,
            round(sum(BilledCost), 4)         AS billed_cost
        FROM "{focus_cost_table}"
        WHERE ChargePeriodStart >= ?
          AND ChargePeriodStart < ? + INTERVAL 1 DAY
          AND (CAST(? AS VARCHAR) IS NULL OR ServiceName = ?)
        GROUP BY ALL
        ORDER BY charge_date, provider, service_name
    """
    result = cost_database.run_select(
        sql,
        parameters=[start_date, end_date, service_name, service_name],
        source_tables=[focus_cost_table],
    )
    return result.as_tool_output()


# ---------------------------------------------------------------- prompt


@server.prompt(title="Investigate a cost change")
def investigate_cost_change(
    service_name: Annotated[
        str, Field(description="FOCUS ServiceName, for example Amazon Bedrock.")
    ],
    change_date: Annotated[str, Field(description="Day the change was noticed, YYYY-MM-DD.")],
) -> str:
    """Step-by-step investigation of a jump or drop in one service's cost."""
    return f"""Investigate the change in {service_name} cost around {change_date} using the Sunstone tools.

1. Call get_daily_cost_by_service for the 14 days before and 7 days after {change_date}, filtered to {service_name}.
2. Say whether the change is real: compare the day with the median of the 14 days before it.
3. If it is real, use run_read_only_query to break the change down by SkuId, ResourceId and RegionId, \
and say whether usage (ConsumedQuantity) or price drove it.
4. Explain the cause in plain English for a senior reader: what changed, by how much in dollars and percent, \
and what to check next.
5. List the SQL you ran under each number, and say whether figures are EffectiveCost or BilledCost."""


if __name__ == "__main__":
    settings = cost_database.settings
    logger.info(
        "Starting Sunstone MCP server over stdio: database=%s, data directory=%s, FOCUS table=%s, "
        "server log=%s, tool-call event log=%s, show tracebacks=%s",
        settings.database_path,
        settings.data_directory,
        settings.focus_cost_table,
        SERVER_LOG_PATH,
        TOOL_CALL_EVENT_LOG_PATH,
        SHOW_TRACEBACKS,
    )
    server.run()
