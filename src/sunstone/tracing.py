"""OpenTelemetry tracing for the HTTP MCP server (`sunstone mcp serve-http`).

FastMCP opens one span per MCP request, such as "tools/call summarize_spend". Sunstone adds
its own steps under it: "service <name>" for the service call (its inputs, result ID and the
size of the answer) and "read <source>" for each database query (its SQL, rows and bytes).
Reads that are not a timed query, such as data held in memory, are events on the service
step. A trace viewer such as Jaeger then lists one trace per request and shows its steps.

Tracing is off unless [tracing] endpoint in src/sunstone/config/mcp_server.toml names an
OTLP/HTTP receiver, such as http://localhost:4318. Sending traces needs the optional
"tracing" packages. The steps below use only the OpenTelemetry API, which does nothing
until start_tracing sets up the SDK, so they cost almost nothing when tracing is off.
"""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from sunstone.config import INSTALL_DIR
from sunstone.logging_setup import MCP_SERVER_SETTINGS_PATH

try:
    from opentelemetry import trace
except ImportError:  # the OpenTelemetry API comes with the optional "mcp" packages
    trace = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.trace import Span
    from opentelemetry.util.types import AttributeValue

logger = logging.getLogger(__name__)

SERVICE_NAME = "sunstone-mcp"
TRACES_PATH = "/v1/traces"  # where an OTLP/HTTP receiver takes traces
INSTRUMENTATION_NAME = "sunstone"
INSTALL_COMMAND = 'pip install -e ".[tracing]"'
DEFAULT_TRACE_VIEWER_URL = "http://localhost:16686"  # Jaeger's own page


class TracingPackagesMissingError(RuntimeError):
    """[tracing] endpoint is set, but the packages that send traces are not installed."""


def tracing_endpoint(settings_path: Path = MCP_SERVER_SETTINGS_PATH) -> str | None:
    """The OTLP/HTTP receiver from [tracing] endpoint, or None when tracing is off (the
    setting is absent or empty). ValueError when it is not an http:// or https:// address."""
    settings = tomllib.loads(settings_path.read_text(encoding="utf-8"))
    endpoint = str(settings.get("tracing", {}).get("endpoint", "")).strip()
    if not endpoint:
        return None
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError(
            f"[tracing] endpoint in {settings_path} must start with http:// or https://, "
            f"such as http://localhost:4318; it is {endpoint!r}."
        )
    return endpoint.rstrip("/")


def traces_url(endpoint: str) -> str:
    """Where traces are sent for an endpoint such as http://localhost:4318."""
    return endpoint.rstrip("/") + TRACES_PATH


def trace_viewer_url(settings_path: Path = MCP_SERVER_SETTINGS_PATH) -> str:
    """Where a person opens a trace: [tracing] viewer_url, such as Jaeger's page at
    http://localhost:16686, which is the default when the setting is absent or empty.
    ValueError when it is not an http:// or https:// address."""
    settings = tomllib.loads(settings_path.read_text(encoding="utf-8"))
    viewer_url = str(settings.get("tracing", {}).get("viewer_url", "")).strip()
    if not viewer_url:
        return DEFAULT_TRACE_VIEWER_URL
    if not viewer_url.startswith(("http://", "https://")):
        raise ValueError(
            f"[tracing] viewer_url in {settings_path} must start with http:// or https://, "
            f"such as {DEFAULT_TRACE_VIEWER_URL}; it is {viewer_url!r}."
        )
    return viewer_url.rstrip("/")


def trace_link(viewer_url: str, trace_id: str) -> str:
    """The page for one trace in Jaeger, by its 32-character hex ID."""
    return f"{viewer_url.rstrip('/')}/trace/{trace_id}"


def service_name(install_dir: Path | None = INSTALL_DIR) -> str:
    """The service Jaeger files this server's traces under: sunstone-mcp for the repository
    install, and sunstone-mcp-<folder name> for an install folder, so that installs sharing
    one Jaeger keep their traces apart."""
    if install_dir is None:
        return SERVICE_NAME
    return f"{SERVICE_NAME}-{install_dir.name.lower()}"


def start_tracing(endpoint: str) -> TracerProvider:
    """Send every span from now on to the OTLP/HTTP receiver at endpoint, in batches.

    Returns the tracer provider: call its shutdown() before the process ends, so spans not
    yet sent are sent. OpenTelemetry allows this once per process.
    """
    try:
        from opentelemetry import trace as trace_api
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError as err:
        raise TracingPackagesMissingError(
            f"[tracing] endpoint is set in {MCP_SERVER_SETTINGS_PATH}, but the "
            f"packages that send traces are not installed. Install them with {INSTALL_COMMAND}, "
            "or empty the setting to turn tracing off."
        ) from err
    service = service_name()
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=traces_url(endpoint)))
    )
    trace_api.set_tracer_provider(provider)
    logger.info("Sending traces to %s as service %s.", traces_url(endpoint), service)
    return provider


@contextmanager
def traced_step(name: str, attributes: Mapping[str, AttributeValue]) -> Iterator[Span | None]:
    """A span named name under the current one, for the duration of the block. An exception
    leaving the block is recorded on the span, which is marked as an error. Yields None when
    the OpenTelemetry API is not installed."""
    if trace is None:
        yield None
        return
    tracer = trace.get_tracer(INSTRUMENTATION_NAME)
    with tracer.start_as_current_span(name, attributes=dict(attributes)) as span:
        yield span


def note_on_current_step(name: str, attributes: Mapping[str, AttributeValue]) -> None:
    """Record an event, such as a data read, on the current span, if there is one."""
    if trace is not None:
        trace.get_current_span().add_event(name, attributes=dict(attributes))


def label_current_step(key: str, value: AttributeValue) -> None:
    """Set an attribute on the current span, if there is one."""
    if trace is not None:
        trace.get_current_span().set_attribute(key, value)
