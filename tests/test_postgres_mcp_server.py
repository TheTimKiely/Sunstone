"""The MCP server's tools against a disposable PostgreSQL database holding the example company.

Set SUNSTONE_TEST_DATABASE_URL to run these. They check two things: the metric tools send
the same numbers metrics.py gives the dashboard, and run_read_only_query cannot change data.
"""

from __future__ import annotations

import asyncio
import os

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("mcp")
from company_database import company_database_with_read_only_role  # noqa: E402
from mcp import Client  # noqa: E402 - needs the optional mcp dependency checked above

from sunstone import ai_services, metrics, read_only_query, reporting  # noqa: E402
from sunstone.json_values import to_json_value  # noqa: E402
from sunstone.mcp_server import create_server  # noqa: E402
from sunstone.read_only_query import QueryRefusedError, run_read_only_query  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

# A month of the example company's AI period, with charges from every provider.
BILLING_PERIOD = "2026-10"


@pytest.fixture(scope="module")
def company_settings(tmp_path_factory: pytest.TempPathFactory):
    with company_database_with_read_only_role(tmp_path_factory.mktemp("mcp")) as settings:
        yield settings


@pytest.fixture
def call_tool(company_settings, monkeypatch: pytest.MonkeyPatch):
    """Calls one tool of a server connected to the example company's database."""
    # reporting.read_provider_charges reads DATABASE_URL itself, as the dashboard does.
    monkeypatch.setenv("DATABASE_URL", company_settings.database_url)
    server = create_server(company_settings)

    def call(name: str, arguments: dict):
        async def run():
            async with Client(server) as client:
                return await client.call_tool(name, arguments)

        return asyncio.run(run())

    return call


def test_daily_cost_by_service_sends_the_dashboards_numbers(call_tool, company_settings):
    result = call_tool("daily_cost_by_service", {"billing_period": BILLING_PERIOD})

    assert not result.is_error, result.content[0].text
    output = result.structured_content
    expected_rows = metrics.daily_cost_by_service(reporting.read_provider_charges(BILLING_PERIOD))
    assert output["rows"] == to_json_value(expected_rows)
    assert output["row_count"] > 0
    assert output["billing_currency"] == "USD"
    assert output["source"].startswith("sunstone.fact_cost")


def test_ai_services_only_keeps_the_services_ai_services_py_counts_as_ai(call_tool):
    result = call_tool(
        "usage_cost_by_service", {"billing_period": BILLING_PERIOD, "ai_services_only": True}
    )

    sent_services = {row["Service"] for row in result.structured_content["rows"]}
    ai_services_billed = {
        charge["service_name"]
        for charge in reporting.read_provider_charges(BILLING_PERIOD)
        if ai_services.is_ai_service(charge["service_category"], charge["service_name"])
        and charge["charge_category"] == metrics.CHARGE_CATEGORY_USAGE
    }
    # The example company bills "Model API" and "AI Assistant Seats" under ServiceCategory
    # "AI and Machine Learning".
    assert sent_services == ai_services_billed
    assert sent_services


def test_allocation_coverage_on_both_cost_bases(call_tool):
    result = call_tool(
        "allocation_coverage",
        {"first_billing_period": "2026-09", "last_billing_period": BILLING_PERIOD},
    )

    coverage = result.structured_content["coverage_by_cost_basis"]
    assert set(coverage) == {metrics.COST_BASIS_BILLED, metrics.COST_BASIS_USAGE_BEFORE_CREDITS}
    assert coverage[metrics.COST_BASIS_BILLED][0]["Provider"] == metrics.ALL_PROVIDERS


def test_tables_and_columns_are_listed(call_tool):
    tables = call_tool("list_sunstone_tables", {}).structured_content["tables"]
    columns = call_tool("describe_sunstone_table", {"table_name": "fact_cost"}).structured_content

    assert {"fact_cost", "v_cost_allocated", "provenance_events"} <= {
        table["table_name"] for table in tables
    }
    assert "effective_cost" in {column["column_name"] for column in columns["columns"]}
    assert call_tool("describe_sunstone_table", {"table_name": "no_such_table"}).is_error


def test_run_read_only_query_answers_and_names_the_tables_it_read(call_tool):
    result = call_tool(
        "run_read_only_query",
        {
            "sql": "SELECT billing_currency, sum(effective_cost) AS effective_cost "
            "FROM v_cost_allocated WHERE service_name LIKE 'Amazon%' GROUP BY billing_currency"
        },
    )

    output = result.structured_content
    assert not result.is_error, result.content[0].text
    assert output["columns"] == ["billing_currency", "effective_cost"]
    assert output["rows"][0][0] == "USD"
    # A view is reported as the tables it reads.
    assert "sunstone.fact_cost" in output["source"]


@pytest.mark.parametrize(
    "model_sql",
    [
        "DELETE FROM sunstone.fact_cost",
        "SELECT 1; DROP TABLE sunstone.fact_cost",
        "SELECT 1) AS escaped; DROP TABLE sunstone.fact_cost; SELECT * FROM (SELECT 1",
        "WITH gone AS (DELETE FROM sunstone.fact_cost RETURNING *) SELECT count(*) FROM gone",
        "SELECT pg_read_file('postgresql.conf')",
    ],
)
def test_model_written_sql_cannot_change_data_or_read_server_files(
    call_tool, company_settings, model_sql
):
    result = call_tool("run_read_only_query", {"sql": model_sql})

    assert result.is_error
    with psycopg.connect(company_settings.database_url) as conn:
        assert conn.execute("SELECT count(*) FROM sunstone.fact_cost").fetchone()[0] > 0


def test_rows_beyond_the_limit_are_left_out_and_reported(company_settings):
    result = run_read_only_query(
        company_settings.mcp_database_url, "SELECT n FROM generate_series(1, 600) AS n"
    )

    assert len(result.rows) == read_only_query.MAX_ROWS_RETURNED
    assert result.was_truncated


def test_a_slow_query_is_stopped(company_settings, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(read_only_query, "STATEMENT_TIMEOUT_SECONDS", 1)

    with pytest.raises(QueryRefusedError, match="stopped after 1 seconds"):
        run_read_only_query(company_settings.mcp_database_url, "SELECT pg_sleep(5)")


def test_the_owner_role_is_refused_for_model_written_sql(company_settings):
    with pytest.raises(QueryRefusedError, match="will not run model-written SQL"):
        run_read_only_query(company_settings.database_url, "SELECT 1")


def test_every_table_and_view_says_what_it_holds(company_settings):
    """Control 3 of docs/MCP_SERVER.md: a new table without a description fails here, so the
    assistant is never left to guess what a table means. Add one in a new sql/ migration."""
    with psycopg.connect(company_settings.database_url) as conn:
        undescribed = conn.execute(
            """
            SELECT c.relname
            FROM pg_class AS c
            WHERE c.relnamespace = 'sunstone'::regnamespace
              AND c.relkind IN ('r', 'p', 'v', 'm')
              AND obj_description(c.oid, 'pg_class') IS NULL
            ORDER BY c.relname
            """
        ).fetchall()

    assert undescribed == []


def test_descriptions_say_what_the_data_cannot_show(call_tool):
    usage = call_tool("describe_sunstone_table", {"table_name": "fact_ai_usage"})

    output = usage.structured_content
    assert "cannot show whether the model affects quality" in output["description"]
    model_column = next(
        column for column in output["columns"] if column["column_name"] == "model_id"
    )
    assert "chosen at random" in model_column["description"]
    tables = call_tool("list_sunstone_tables", {}).structured_content["tables"]
    assert all(table["description"] for table in tables)


def test_every_query_result_carries_the_notes_on_the_tables_it_read(call_tool):
    result = call_tool(
        "run_read_only_query",
        {
            "sql": "SELECT u.model_id, count(*) AS requests "
            "FROM fact_ai_usage AS u JOIN fact_task AS t ON t.task_id = u.task_id "
            "GROUP BY u.model_id"
        },
    )

    output = result.structured_content
    assert not result.is_error, result.content[0].text
    notes = output["notes_on_tables_read"]
    assert set(notes) == {"sunstone.fact_ai_usage", "sunstone.fact_task"}
    assert "chosen at random" in notes["sunstone.fact_ai_usage"]
    assert "leave those rows out" in notes["sunstone.fact_task"]
    assert output["evidence"].startswith("Exploratory")
