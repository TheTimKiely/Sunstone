"""OpenTelemetry tracing for the HTTP MCP server: each MCP request is one trace, with
Sunstone's service call and data reads as steps under FastMCP's span for the request."""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from typer.testing import CliRunner

from sunstone import cli, tracing
from sunstone.adapters.mcp_http_server import create_server, question_id_for
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.data_access.read_only_database import read_frame
from sunstone.logging_setup import (
    MCP_HTTP_LOG_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    ClefFormatter,
    configure_logging_for_mcp_server,
    remove_logging_handlers,
)
from sunstone.mcp_call_results import MCP_HTTP_RESULTS_FILE_NAME, CallResultsFile

_EXPORTER = InMemorySpanExporter()


@pytest.fixture
def finished_spans():
    """The spans finished during the test. OpenTelemetry's tracer provider can be set only
    once per process, so the first use sets one that keeps spans in memory."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
        trace.set_tracer_provider(provider)
    _EXPORTER.clear()
    yield _EXPORTER.get_finished_spans
    _EXPORTER.clear()


@pytest.fixture(scope="module")
def server():
    return create_server(InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY))


def named(spans: tuple[ReadableSpan, ...], name: str) -> ReadableSpan:
    """The one span of that name. The test client records its own CLIENT span for each call
    too, so for a request this is the server's span."""
    (span,) = [span for span in spans if span.name == name and span.kind is not SpanKind.CLIENT]
    return span


def settings_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "mcp_server.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[tracing]\nendpoint = "http://localhost:4318"\n', "http://localhost:4318"),
        ('[tracing]\nendpoint = ""\n', None),
        ("[logging]\nformat = 'text'\n", None),
    ],
)
def test_the_endpoint_setting_turns_tracing_on_only_when_it_names_an_address(
    tmp_path, text, expected
):
    assert tracing.tracing_endpoint(settings_file(tmp_path, text)) == expected


def test_an_endpoint_that_is_not_a_web_address_is_refused(tmp_path):
    path = settings_file(tmp_path, '[tracing]\nendpoint = "localhost:4318"\n')

    with pytest.raises(ValueError, match=r"\[tracing\] endpoint .* must start with http"):
        tracing.tracing_endpoint(path)


@pytest.mark.anyio
async def test_a_tool_call_is_one_trace_with_the_service_and_its_reads_under_it(
    finished_spans, server, tmp_path
):
    log_file = configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_LOG_FILE_NAME, log_format=MCP_HTTP_LOG_FORMAT
    )
    async with Client(server) as client:
        result = await client.call_tool("summarize_spend", {"period": "2026-11"})
    remove_logging_handlers()

    spans = finished_spans()
    request = named(spans, "tools/call summarize_spend")
    service = named(spans, "service summarize_spend")
    (request_id,) = set(re.findall(r"\[req=([0-9a-f]{8})\]", log_file.read_text("utf-8")))
    assert request.kind is SpanKind.SERVER
    assert request.attributes["sunstone.request_id"] == request_id
    assert service.parent.span_id == request.context.span_id
    assert service.context.trace_id == request.context.trace_id
    assert service.attributes["sunstone.input.period"] == "2026-11"
    assert service.attributes["sunstone.input.group_by"] == "provider"
    assert "sunstone.input.data" not in service.attributes  # where data comes from, not asked
    assert service.attributes["sunstone.result_id"] == result.structured_content["result_id"]
    assert service.attributes["sunstone.rows_returned"] >= 1
    reads = [event for event in service.events if event.name.startswith("read ")]
    assert reads and all(event.attributes["sunstone.rows"] >= 0 for event in reads)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[tracing]\nviewer_url = "http://jaeger.local:16686/"\n', "http://jaeger.local:16686"),
        ('[tracing]\nviewer_url = ""\n', "http://localhost:16686"),
        ('[tracing]\nendpoint = ""\n', "http://localhost:16686"),
    ],
)
def test_the_trace_viewer_defaults_to_jaeger_on_this_computer(tmp_path, text, expected):
    assert tracing.trace_viewer_url(settings_file(tmp_path, text)) == expected


def test_a_trace_viewer_that_is_not_a_web_address_is_refused(tmp_path):
    with pytest.raises(ValueError, match="viewer_url"):
        tracing.trace_viewer_url(settings_file(tmp_path, '[tracing]\nviewer_url = "jaeger"\n'))


def test_a_trace_link_opens_the_trace_by_its_id():
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    assert (
        tracing.trace_link("http://localhost:16686", trace_id)
        == f"http://localhost:16686/trace/{trace_id}"
    )


@pytest.mark.anyio
async def test_the_request_span_names_the_question_and_the_client(finished_spans, server):
    question = "What did we spend on AI in November?"
    async with Client(server) as client:
        await client.call_tool("summarize_spend", {"period": "2026-11", "question": question})
        await client.call_tool("check_data_freshness", {})

    spans = finished_spans()
    asked = named(spans, "tools/call summarize_spend")
    unasked = named(spans, "tools/call check_data_freshness")
    assert asked.attributes["sunstone.question"] == question
    assert asked.attributes["sunstone.question_id"] == question_id_for(question)
    assert asked.attributes["sunstone.client"].startswith("fastmcp ")
    assert asked.attributes["mcp.session.id"]  # FastMCP's own label: the MCP session
    assert "sunstone.question" not in unasked.attributes
    assert "sunstone.question_id" not in unasked.attributes
    assert unasked.attributes["sunstone.client"].startswith("fastmcp ")


@pytest.mark.anyio
async def test_the_trace_carries_none_of_what_the_call_returned(finished_spans, tmp_path):
    """What a call returned is kept in the results file only (mcp_call_results)."""
    results = CallResultsFile(tmp_path / MCP_HTTP_RESULTS_FILE_NAME)
    server = create_server(
        InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY), results=results
    )
    try:
        async with Client(server) as client:
            received = await client.call_tool_mcp("summarize_spend", {"period": "2026-11"})
    finally:
        results.close()

    total = received.structured_content["answer"]["total"]
    spans = finished_spans()
    values = [str(value) for span in spans for value in span.attributes.values()]
    values += [
        str(value)
        for span in spans
        for event in span.events
        for value in event.attributes.values()
    ]
    assert not [value for value in values if total in value]


@pytest.mark.anyio
async def test_a_failed_call_marks_its_steps_as_errors(finished_spans, server):
    async with Client(server) as client:
        with pytest.raises(ToolError):
            await client.call_tool("summarize_spend", {"period": "whenever"})

    spans = finished_spans()
    assert named(spans, "service summarize_spend").status.status_code is StatusCode.ERROR
    assert named(spans, "tools/call summarize_spend").status.status_code is StatusCode.ERROR


class FakeCursor:
    description = [type("Column", (), {"name": "amount"})()]

    def fetchall(self):
        return [("1.5",), ("2.5",)]


class FakeConnection:
    def execute(self, sql, params=None):
        return FakeCursor()


def test_a_database_query_is_a_timed_step_with_its_sql_and_size(finished_spans):
    sql = "SELECT amount FROM sunstone.fact_cost WHERE period = %s"

    with tracing.traced_step("service example", {}):
        frame = read_frame(FakeConnection(), "sunstone.fact_cost", sql, ("2026-11",))

    spans = finished_spans()
    read = named(spans, "read sunstone.fact_cost")
    service = named(spans, "service example")
    assert len(frame) == 2
    assert read.parent.span_id == service.context.span_id
    assert read.attributes["db.query.text"] == sql  # placeholders only, never the values
    assert read.attributes["db.system.name"] == "postgresql"
    assert read.attributes["sunstone.rows"] == 2
    assert read.attributes["sunstone.bytes"] > 0
    assert [event.name for event in service.events] == ["read sunstone.fact_cost"]


def test_seq_events_carry_the_trace_and_span_they_were_logged_in(finished_spans):
    record = logging.LogRecord("sunstone.example", logging.INFO, __file__, 1, "Inside.", (), None)
    outside = json.loads(ClefFormatter().format(record))

    with tracing.traced_step("service example", {}) as span:
        inside = json.loads(ClefFormatter().format(record))

    assert "@tr" not in outside and "@sp" not in outside
    assert inside["@tr"] == format(span.get_span_context().trace_id, "032x")
    assert inside["@sp"] == format(span.get_span_context().span_id, "016x")


class FakeProvider:
    def __init__(self) -> None:
        self.shut_down = False

    def shutdown(self) -> None:
        self.shut_down = True


@pytest.fixture
def serve_http_without_serving(monkeypatch, tmp_path):
    """Runs `sunstone mcp serve-http` with no server and no real tracing; records calls.
    The endpoint is chosen by the test, never read from the real mcp_server.toml."""
    import uvicorn

    import sunstone.adapters.mcp_http_server as mcp_http_server

    calls: dict[str, object] = {}
    provider = FakeProvider()

    def use_endpoint(endpoint: str | None) -> None:
        monkeypatch.setattr(
            mcp_http_server,
            "serve_http_settings",
            lambda: mcp_http_server.ServeHttpSettings(tmp_path, "text", endpoint),
        )

    monkeypatch.setattr(mcp_http_server, "create_app", lambda **_: "app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.update(served=app))

    def start_tracing(endpoint: str) -> FakeProvider:
        calls["tracing_to"] = endpoint
        return provider

    monkeypatch.setattr(tracing, "start_tracing", start_tracing)
    yield calls, provider, use_endpoint
    remove_logging_handlers()


def test_serve_http_sends_traces_when_an_endpoint_is_set(serve_http_without_serving):
    from sunstone.adapters.mcp_http_server import SendTracesOnShutdown

    calls, provider, use_endpoint = serve_http_without_serving
    use_endpoint("http://localhost:4318")

    result = CliRunner().invoke(cli.app, ["mcp", "serve-http"])

    assert result.exit_code == 0, result.output
    assert calls["tracing_to"] == "http://localhost:4318"
    # The served app sends unsent traces when it shuts down (test_serve_http_reload.py).
    served = calls["served"]
    assert isinstance(served, SendTracesOnShutdown) and served.tracer_provider is provider
    assert "Traces: http://localhost:4318/v1/traces" in result.output


def test_serve_http_does_not_trace_without_an_endpoint(serve_http_without_serving):
    calls, _, use_endpoint = serve_http_without_serving
    use_endpoint(None)

    result = CliRunner().invoke(cli.app, ["mcp", "serve-http"])

    assert result.exit_code == 0, result.output
    assert calls == {"served": "app"}
    assert "Traces:" not in result.output


def test_tracing_without_its_packages_says_how_to_install_them(monkeypatch):
    monkeypatch.setitem(sys.modules, "opentelemetry.exporter.otlp.proto.http.trace_exporter", None)

    with pytest.raises(
        tracing.TracingPackagesMissingError, match=r'pip install -e "\.\[tracing\]"'
    ):
        tracing.start_tracing("http://localhost:4318")
