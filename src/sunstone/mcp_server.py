"""Sunstone's MCP server: lets an AI assistant, such as the Claude desktop app, read Sunstone's
FOCUS billing data and metrics.

MCP (Model Context Protocol) is the open standard for connecting AI assistants to tools and
data. An MCP server offers three kinds of things, and this one has each:

- Resource (material the app can attach to a conversation):
    sunstone://docs/glossary      docs/glossary.md, Sunstone's FinOps terms in plain English
- Tools (actions the model chooses to call):
    list_sunstone_tables          the tables and views in the sunstone schema
    describe_sunstone_table       one table's or view's columns
    daily_cost_by_service         metrics.daily_cost_by_service for one billing month
    usage_cost_by_service         metrics.usage_cost_by_service for one billing month
    allocation_coverage           metrics.allocation_coverage over a range of billing months
    provenance_trail              where each loaded file came from (provenance.py)
    run_read_only_query           one model-written SELECT, as a read-only role
- Prompt (a request template the user picks from a menu):
    investigate_cost_change

The metric tools call metrics.py through the same readers as the dashboard, so the model
sees exactly the numbers the dashboard shows. Every tool only reads.

Results travel as JSON: amounts as exact decimal text (never floating point), each labeled
with its cost type and BillingCurrency. When files were loaded or made is in local time
(sunstone.local_time); charge days, billing months and the rows of run_read_only_query are in
UTC, as stored.

Start it with `sunstone mcp serve`; an AI app normally starts it for you. Standard output
carries the MCP messages, so this module never prints; it logs to standard error and
logs/sunstone.log. Setup: docs/MCP_SERVER.md.
"""

from __future__ import annotations

import functools
import json
import logging
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from psycopg.conninfo import conninfo_to_dict
from pydantic import Field

from sunstone import ai_services, metrics, reporting
from sunstone.answer_rules import SHOW_YOUR_WORK_RULES
from sunstone.config import REPO_ROOT, Settings
from sunstone.cost_allocation import read_allocated_charges
from sunstone.db import connection
from sunstone.json_values import to_json_value
from sunstone.local_time import configured_zone, local_text, to_local
from sunstone.logging_setup import configure_logging_for_mcp_server, human_size
from sunstone.provenance import BILLING_PERIOD_PATTERN, read_provenance_trail
from sunstone.read_only_query import (
    MAX_ROWS_RETURNED,
    STATEMENT_TIMEOUT_SECONDS,
    QueryRefusedError,
    ReadOnlyQueryResult,
    run_read_only_query,
)

logger = logging.getLogger(__name__)

GLOSSARY_PATH = REPO_ROOT / "docs" / "glossary.md"
GLOSSARY_URI = "sunstone://docs/glossary"
RESULT_DESTINATION = "the MCP client"
FACT_COST_TABLE = "sunstone.fact_cost"

READ_ONLY_TOOL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,  # works only with Sunstone's own database
)

BillingPeriod = Annotated[
    str,
    Field(
        pattern=f"^{BILLING_PERIOD_PATTERN.pattern}$",
        description="A billing month as YYYY-MM, such as 2026-11.",
    ),
]
ServiceNameFilter = Annotated[
    str | None,
    Field(description="Only this FOCUS ServiceName, exactly as billed, such as Amazon Bedrock."),
]
AiServicesOnly = Annotated[
    bool,
    Field(
        description="Only AI services, as defined in ai_services.py (Amazon Bedrock, Vertex AI)."
    ),
]


def server_instructions() -> str:
    """What the model is told about Sunstone when it connects."""
    ai_service_names = ", ".join(ai_services.AI_SERVICE_NAME_PARTS)
    return f"""\
Sunstone holds cloud billing data from AWS and Google Cloud in FOCUS format (the FinOps Open
Cost and Usage Specification), plus a synthetic example company, in PostgreSQL schema
sunstone. Columns are FOCUS names in snake case: BilledCost is billed_cost. Most rows are the
example company: its AI effects come from a simulation's settings, so it shows how a
measurement works, not what AI does in a real company.

Main tables and views:
- fact_cost: one row per charge. Rows loaded from a provider's FOCUS export have
  provider_snapshot_id set; ServiceProviderName (FOCUS 1.3 and later) is stored in
  provider_name too.
- v_cost_allocated: each charge with its division, project and use case, and whether a tag,
  a rule or nothing (untagged) decided it.
- provider_usage_metric: provider-reported usage such as Amazon Bedrock calls and tokens.
- provenance_events: where each loaded file came from (see the provenance_trail tool).

Rules for answers:
- Always say which cost type a number is: billed cost (as invoiced), effective cost (after
  discounts, commitments spread over time), list cost (public price) or contracted cost.
  Never call a number just "cost".
- Never add amounts in different BillingCurrency values.
- Charge days and billing months are UTC and start-inclusive, end-exclusive, like FOCUS charge
  periods. Never move them to another time zone: they would stop matching the invoices.
- Give the user any other time, such as when data was loaded, in local time. provenance_trail
  already does. run_read_only_query returns times as stored, in UTC (ending in Z): convert
  them. The local time when this server started was {local_text(datetime.now(UTC))}.
- AI services are those with ServiceCategory "{ai_services.AI_SERVICE_CATEGORY}" or a
  ServiceName containing {ai_service_names}.
- If the data does not contain something, such as per-request token counts, say so rather
  than estimating it.

Prefer the metric tools (daily_cost_by_service, usage_cost_by_service, allocation_coverage):
they use the same definitions as the dashboard. Use run_read_only_query for anything else.

{SHOW_YOUR_WORK_RULES}
"""


def create_server(settings: Settings) -> MCPServer:
    """The MCP server with Sunstone's resource, tools and prompt, for these settings."""
    server = MCPServer(
        name="sunstone",
        title="Sunstone FinOps",
        version="0.1.0",
        instructions=server_instructions(),
    )

    # ---------------------------------------------------------------- resource

    @server.resource(
        GLOSSARY_URI,
        name="glossary",
        title="Sunstone glossary",
        description="FinOps and FOCUS terms used in Sunstone, in plain English.",
        mime_type="text/markdown",
    )
    def read_glossary() -> str:
        glossary = GLOSSARY_PATH.read_text(encoding="utf-8")
        logger.info(
            "Sent the glossary from %s to %s (%s).",
            GLOSSARY_PATH,
            RESULT_DESTINATION,
            human_size(len(glossary.encode("utf-8"))),
        )
        return glossary

    # ---------------------------------------------------------------- tools

    @server.tool(title="List Sunstone tables", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def list_sunstone_tables() -> dict[str, Any]:
        """List the tables and views in Sunstone's PostgreSQL schema, sunstone, each with its
        description: what it holds, how it joins, and what its data can and cannot show.

        Row counts are PostgreSQL's estimates from its last ANALYZE: close, not exact, and
        empty for a table not analyzed yet. Use describe_sunstone_table for the columns.
        """
        rows = read_rows(settings, LIST_TABLES_SQL)
        return {"source": "PostgreSQL catalog (pg_class)", "tables": rows, "row_count": len(rows)}

    @server.tool(title="Describe a Sunstone table", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def describe_sunstone_table(
        table_name: Annotated[
            str, Field(description="A table or view in schema sunstone, such as fact_cost.")
        ],
    ) -> dict[str, Any]:
        """The description of one table or view in schema sunstone, and its columns with their
        data types and descriptions. Read the descriptions before drawing conclusions: they
        say how the table joins and what its data can and cannot show.

        FOCUS columns use the specification's names in snake case: ChargePeriodStart is
        charge_period_start.
        """
        columns = read_rows(settings, DESCRIBE_TABLE_SQL, (table_name,))
        if not columns:
            raise ToolError(
                f"There is no table or view named {table_name!r} in schema sunstone. "
                "Call list_sunstone_tables for the names."
            )
        table_description = read_rows(settings, TABLE_DESCRIPTION_SQL, (table_name,))
        return {
            "source": "PostgreSQL catalog (pg_attribute, with COMMENT ON descriptions)",
            "table_name": f"sunstone.{table_name}",
            "description": table_description[0]["description"],
            "columns": columns,
            "row_count": len(columns),
        }

    @server.tool(title="Daily cost by service", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def daily_cost_by_service(
        billing_period: BillingPeriod,
        service_name: ServiceNameFilter = None,
        ai_services_only: AiServicesOnly = False,
    ) -> dict[str, Any]:
        """Billed cost and effective cost per UTC day, provider and FOCUS ServiceName, for the
        provider charges of one billing month.

        Uses metrics.daily_cost_by_service, the same definition as the dashboard. Effective
        cost is the better basis for spotting a change in usage; billed cost matches the
        invoice. A whole month of every service can be several hundred rows, so filter by
        service_name or ai_services_only when you can.
        """
        charges = select_charges(
            reporting.read_provider_charges(billing_period), service_name, ai_services_only
        )
        return metric_output(
            charges,
            metrics.daily_cost_by_service(charges),
            billing_period=billing_period,
            cost_types="Billed cost (as invoiced) and effective cost (after discounts, "
            "commitments spread over time), all charge categories",
        )

    @server.tool(title="Usage cost by service", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def usage_cost_by_service(
        billing_period: BillingPeriod,
        ai_services_only: AiServicesOnly = False,
    ) -> dict[str, Any]:
        """Effective cost and list cost of Usage charges per provider and FOCUS ServiceName,
        for one billing month: what each service's usage costs before credits.

        Uses metrics.usage_cost_by_service. Credits are separate Credit charges in FOCUS and
        are left out, so this is what AI services will cost once credits run out.
        """
        charges = select_charges(
            reporting.read_provider_charges(billing_period), None, ai_services_only
        )
        return metric_output(
            charges,
            metrics.usage_cost_by_service(charges),
            billing_period=billing_period,
            cost_types="Effective cost and list cost of Usage charges (before credits)",
        )

    @server.tool(title="Allocation coverage", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def allocation_coverage(
        first_billing_period: BillingPeriod,
        last_billing_period: BillingPeriod,
    ) -> dict[str, Any]:
        """How much spend is allocated to a division by tag, by rule, or left Untagged, per
        provider, for the billing months from first to last, both included.

        Uses metrics.allocation_coverage on sunstone.v_cost_allocated, shown on two cost
        bases: billed cost (as invoiced, after credits) and usage before credits (effective
        cost of Usage charges). Spend by division can be trusted only as far as it is
        allocated.
        """
        range_start = reporting.billing_month_bounds(first_billing_period)[0].date()
        range_end = reporting.billing_month_bounds(last_billing_period)[1].date()
        if range_end <= range_start:
            raise ToolError("last_billing_period must not be before first_billing_period.")
        with connection(settings) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            charges = read_allocated_charges(conn, range_start, range_end)
        coverage = {
            cost_basis: metrics.allocation_coverage(charges, cost_basis)
            for cost_basis in (metrics.COST_BASIS_BILLED, metrics.COST_BASIS_USAGE_BEFORE_CREDITS)
        }
        return {
            "source": "sunstone.v_cost_allocated",
            "billing_periods": f"{first_billing_period} to {last_billing_period}, both included",
            "billing_currency": single_billing_currency(charges),
            "coverage_by_cost_basis": coverage,
            "charge_count": len(charges),
            "row_count": sum(len(rows) for rows in coverage.values()),
        }

    @server.tool(title="Provenance trail", annotations=READ_ONLY_TOOL)
    @logged_tool_call
    def provenance_trail() -> dict[str, Any]:
        """Where each loaded file came from: when it was loaded and into which table, the step
        that made the file (a download, transformation or generation), and the step before.
        Times are local, with their offset from UTC.

        Answers "where did this data come from, and when was it retrieved?" Read from
        sunstone.provenance_events, which `sunstone provenance load` brings up to date.
        """
        with connection(settings) as conn:
            rows = [with_local_times(row) for row in read_provenance_trail(conn)]
        return {"source": "sunstone.provenance_events", "files": rows, "row_count": len(rows)}

    @server.tool(
        title="Run a read-only SQL query",
        annotations=READ_ONLY_TOOL,
        description=(
            "Run one PostgreSQL SELECT against schema sunstone and return the rows. Use it for "
            "questions the metric tools do not answer, and show the SQL in your answer. One "
            "SELECT or WITH ... SELECT only; tables may be written with or without 'sunstone.'. "
            "The result includes notes_on_tables_read: the descriptions of the tables the query "
            "read, saying what their data can and cannot show. Read them before concluding. "
            "Results are exploratory: say so, and follow the show-your-work rules. "
            f"At most {MAX_ROWS_RETURNED} rows come back, so aggregate with SUM and GROUP BY "
            "rather than listing raw charges, and a query is stopped after "
            f"{STATEMENT_TIMEOUT_SECONDS} seconds. Sum amounts within one billing_currency "
            "only, and name the cost type of every amount (billed_cost, effective_cost, "
            "list_cost, contracted_cost). Runs as a database role that can only read."
        ),
    )
    @logged_tool_call
    def run_read_only_query(
        sql: Annotated[str, Field(description="One PostgreSQL SELECT statement.")],
    ) -> dict[str, Any]:
        if not settings.mcp_database_url:
            raise ToolError(
                "run_read_only_query is not set up: SUNSTONE_MCP_DATABASE_URL is missing from "
                ".env. The other tools work without it. docs/MCP_SERVER.md explains the setup."
            )
        result = run_model_query(settings.mcp_database_url, sql)
        return {
            "source": ", ".join(result.source_tables) or "no tables",
            "columns": result.columns,
            "rows": [[row[column] for column in result.columns] for row in result.rows],
            "row_count": len(result.rows),
            "was_truncated": result.was_truncated,
            "notes_on_tables_read": result.table_descriptions,
            "evidence": "Exploratory: a model-written query, not a tested metric definition.",
        }

    # ---------------------------------------------------------------- prompt

    @server.prompt(title="Investigate a cost change")
    def investigate_cost_change(
        service_name: Annotated[str, Field(description="FOCUS ServiceName, such as Vertex AI.")],
        billing_period: Annotated[str, Field(description="Billing month, YYYY-MM.")],
        change_date: Annotated[str, Field(description="Day the change was seen, YYYY-MM-DD.")],
    ) -> str:
        """Step-by-step investigation of a jump or drop in one service's spend."""
        return f"""\
Investigate the change in {service_name} spend around {change_date} with the Sunstone tools.

1. Call daily_cost_by_service for billing period {billing_period}, service_name
   "{service_name}". If {change_date} is near the start of the month, also call it for the
   month before.
2. Decide whether the change is real: compare the day's effective cost with the median of
   the 14 days before it.
3. If it is real, use run_read_only_query on sunstone.fact_cost to split that day by sku_id,
   resource_id, region_id and charge_category. Say whether usage (consumed_quantity, with
   its consumed_unit) or price drove it, and whether credits offset it.
4. Explain the cause in plain English for a senior reader: what changed, by how much in
   money and percent, which cost type each figure is, and what to check next.

{SHOW_YOUR_WORK_RULES}"""

    @server.prompt(title="Answer an open question")
    def answer_open_question(
        question: Annotated[str, Field(description="The question, in your own words.")],
    ) -> str:
        """A question no tool or dashboard page was built for, answered with its work shown."""
        return f"""\
Answer this question from Sunstone's data: {question}

Before writing any SQL, call list_sunstone_tables, then describe_sunstone_table for each
table you plan to use, and say in one sentence whether the data can answer the question. If
it cannot, say so and stop.

{SHOW_YOUR_WORK_RULES}"""

    return server


# ------------------------------------------------------------------------ tool helpers

LIST_TABLES_SQL = """
-- Every table and view in schema sunstone, with its description (sql/015). reltuples is
-- PostgreSQL's row estimate from its last ANALYZE; it is -1 for a table never analyzed,
-- shown here as empty.
SELECT
    c.relname AS table_name,
    CASE c.relkind
        WHEN 'v' THEN 'view'
        WHEN 'm' THEN 'materialized view'
        ELSE 'table'
    END AS table_type,
    CASE
        WHEN c.relkind IN ('r', 'p') AND c.reltuples >= 0 THEN c.reltuples::bigint
    END AS estimated_row_count,
    obj_description(c.oid, 'pg_class') AS description
FROM pg_class AS c
WHERE c.relnamespace = 'sunstone'::regnamespace
  AND c.relkind IN ('r', 'p', 'v', 'm')
ORDER BY c.relname
"""

DESCRIBE_TABLE_SQL = """
-- The columns of one table or view, in order, with their descriptions (sql/015).
-- to_regclass returns nothing for a name that does not exist, so no rows come back.
SELECT
    a.attname AS column_name,
    format_type(a.atttypid, a.atttypmod) AS data_type,
    NOT a.attnotnull AS is_nullable,
    col_description(a.attrelid, a.attnum) AS description
FROM pg_attribute AS a
WHERE a.attrelid = to_regclass('sunstone.' || quote_ident(%s))
  AND a.attnum > 0
  AND NOT a.attisdropped
ORDER BY a.attnum
"""

TABLE_DESCRIPTION_SQL = """
SELECT obj_description(to_regclass('sunstone.' || quote_ident(%s)), 'pg_class') AS description
"""


def read_rows(settings: Settings, sql: str, parameters: tuple = ()) -> list[dict[str, Any]]:
    """Rows of Sunstone's own fixed SQL, in a read-only transaction on DATABASE_URL."""
    with connection(settings) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        cursor = conn.execute(sql, parameters)
        names = [column.name for column in cursor.description]
        return [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]


def with_local_times(row: dict[str, Any]) -> dict[str, Any]:
    """The row with its times as ISO 8601 text in local time, such as
    2026-12-06T20:39:00-05:00 (to_json_value would send them in UTC)."""
    return {
        name: to_local(value).isoformat() if isinstance(value, datetime) else value
        for name, value in row.items()
    }


def select_charges(
    charges: list[dict[str, Any]], service_name: str | None, ai_services_only: bool
) -> list[dict[str, Any]]:
    """The charges of one ServiceName and/or of AI services only. Logs how many were left out."""
    selected = [
        charge
        for charge in charges
        if (service_name is None or charge["service_name"] == service_name)
        and (
            not ai_services_only
            or ai_services.is_ai_service(charge["service_category"], charge["service_name"])
        )
    ]
    if len(selected) != len(charges):
        logger.info(
            "Kept %d of %d charges (service_name=%s, ai_services_only=%s); left out %d.",
            len(selected),
            len(charges),
            service_name or "any",
            ai_services_only,
            len(charges) - len(selected),
        )
    return selected


def single_billing_currency(charges: list[dict[str, Any]]) -> str | None:
    """The one BillingCurrency of these charges (the metrics refuse a mix), or None if none."""
    currencies = {charge["billing_currency"] for charge in charges}
    return next(iter(currencies)) if len(currencies) == 1 else None


def metric_output(
    charges: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    billing_period: str,
    cost_types: str,
) -> dict[str, Any]:
    """A metric tool's result: the rows, with where they came from and what they measure."""
    return {
        "source": f"{FACT_COST_TABLE} (provider charges, billing period {billing_period})",
        "billing_period": billing_period,
        "cost_types": cost_types,
        "billing_currency": single_billing_currency(charges),
        "rows": rows,
        "row_count": len(rows),
        "charge_count": len(charges),
        "note": None if charges else "No provider charges are loaded for this billing period.",
    }


def run_model_query(database_url: str, sql: str) -> ReadOnlyQueryResult:
    """run_read_only_query, with a guard's refusal or PostgreSQL's error passed to the model
    as a ToolError, so it can correct its SQL."""
    try:
        return run_read_only_query(database_url, sql)
    except (QueryRefusedError, psycopg.Error) as exc:
        # logged_tool_call logs the message; the file log also keeps the SQL and traceback.
        logger.debug("The refused or failed query:\n%s", sql, exc_info=True)
        raise ToolError(f"{type(exc).__name__}: {exc}") from exc


def logged_tool_call(tool: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Log each tool call, and make its result JSON-ready.

    The log line names, in order: the source, the destination, the rows and the size sent.
    Errors are never swallowed. A ToolError (a request the tool refused, with a message for
    the model) passes through. A ValueError is a problem with the request or the data, such
    as charges in two currencies: the model gets its message, and logs/sunstone.log keeps the
    traceback. Any other error is a bug: its full traceback is logged and also returned, so it
    is visible wherever you are looking.
    """

    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started = time.monotonic()
        call = (
            f"{tool.__name__}({', '.join(f'{name}={value!r}' for name, value in kwargs.items())})"
        )
        try:
            output = to_json_value(tool(*args, **kwargs))
        except ToolError as exc:
            logger.warning("MCP tool %s did not run: %s", call, exc)
            raise
        except ValueError as exc:
            logger.warning("MCP tool %s could not answer: %s", call, exc)
            logger.debug("Traceback of the ValueError above:", exc_info=True)
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - logged with its traceback and re-raised
            logger.exception("MCP tool %s failed.", call)
            raise ToolError(
                f"Sunstone error in {tool.__name__}:\n{traceback.format_exc()}"
            ) from exc
        size_bytes = len(json.dumps(output).encode("utf-8"))
        logger.info(
            "MCP tool %s: from %s to %s, %s rows, %s, in %.2f seconds.",
            call,
            output.get("source", "Sunstone"),
            RESULT_DESTINATION,
            output.get("row_count", "no"),
            human_size(size_bytes),
            time.monotonic() - started,
        )
        return output

    return wrapper


def describe_connection(database_url: str | None) -> str:
    """user@host:port/database for a log message: never the password."""
    if not database_url:
        return "not set"
    parts = conninfo_to_dict(database_url)
    return (
        f"{parts.get('user', '?')}@{parts.get('host', 'localhost')}:"
        f"{parts.get('port', '5432')}/{parts.get('dbname', '?')}"
    )


def serve() -> None:
    """Run the MCP server over standard input and output until the client disconnects."""
    settings = Settings.from_env()
    configured_zone()  # raises, before serving, for a name that is not a time zone
    log_file = configure_logging_for_mcp_server(settings.log_dir)
    logger.info(
        "Starting the Sunstone MCP server over standard input and output. Metric tools read "
        "PostgreSQL as %s; run_read_only_query reads as %s. Log file: %s.",
        describe_connection(settings.database_url),
        describe_connection(settings.mcp_database_url),
        log_file,
    )
    create_server(settings).run()
