"""`sunstone mcp serve-http --reload`: uvicorn restarts the server when Sunstone's code
changes. Both modes build the app the same way, in app_for_serve_http, which in reload mode
runs again in each new worker process."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import sunstone
from sunstone import cli, tracing
from sunstone.adapters import mcp_http_server
from sunstone.adapters.mcp_http_server import (
    APP_FACTORY,
    SOURCE_DIRECTORY,
    SendTracesOnShutdown,
    ServeHttpSettings,
    app_for_serve_http,
)
from sunstone.logging_setup import remove_logging_handlers


class FakeProvider:
    def __init__(self) -> None:
        self.shut_down = False

    def shutdown(self) -> None:
        self.shut_down = True


@pytest.fixture
def served(monkeypatch, tmp_path):
    """Runs serve-http with uvicorn.run replaced: records what it was given."""
    import uvicorn

    calls: dict[str, object] = {}
    monkeypatch.setattr(
        mcp_http_server,
        "serve_http_settings",
        lambda: ServeHttpSettings(log_dir=tmp_path, log_format="text", tracing_endpoint=None),
    )
    monkeypatch.setattr(
        uvicorn, "run", lambda app, **options: calls.update(app=app, options=options)
    )
    yield calls
    remove_logging_handlers()


def test_reload_serves_the_app_factory_and_watches_sunstone_s_code(served, tmp_path):
    result = CliRunner().invoke(cli.app, ["mcp", "serve-http", "--reload"])

    assert result.exit_code == 0, result.output
    assert served["app"] == APP_FACTORY == ("sunstone.adapters.mcp_http_server:app_for_serve_http")
    options = served["options"]
    assert options["factory"] is True and options["reload"] is True
    assert options["reload_dirs"] == [str(SOURCE_DIRECTORY)]
    assert SOURCE_DIRECTORY == Path(sunstone.__file__).resolve().parent  # src/sunstone
    assert "*.toml" in options["reload_includes"]
    assert options["timeout_graceful_shutdown"] == cli.SHUTDOWN_WAIT_SECONDS
    assert f"Reloads when files in {SOURCE_DIRECTORY} change" in result.output
    # Each worker sets up its own logging; the watcher process does not.
    assert not (tmp_path / "sunstone_mcp_http.log").exists()


def test_without_reload_it_serves_the_app_from_the_same_setup(served, monkeypatch):
    monkeypatch.setattr(mcp_http_server, "app_for_serve_http", lambda: "the app")

    result = CliRunner().invoke(cli.app, ["mcp", "serve-http"])

    assert result.exit_code == 0, result.output
    assert served["app"] == "the app"
    assert "reload" not in served["options"]
    assert "Reloads when" not in result.output


def test_a_bad_setting_stops_serve_http_before_the_server_starts(served, monkeypatch):
    def bad_settings() -> ServeHttpSettings:
        raise ValueError("[tracing] endpoint in mcp_server.toml must start with http://")

    monkeypatch.setattr(mcp_http_server, "serve_http_settings", bad_settings)

    result = CliRunner().invoke(cli.app, ["mcp", "serve-http", "--reload"])

    assert result.exit_code == 1
    assert "must start with http://" in result.output
    assert served == {}


@pytest.fixture
def setup_settings(monkeypatch, tmp_path):
    """app_for_serve_http with chosen settings, no real app and no real tracing."""
    provider = FakeProvider()
    started: list[str] = []

    def start_tracing(endpoint: str) -> FakeProvider:
        started.append(endpoint)
        return provider

    def use(log_format: str, endpoint: str | None) -> None:
        monkeypatch.setattr(
            mcp_http_server,
            "serve_http_settings",
            lambda: ServeHttpSettings(tmp_path, log_format, endpoint),
        )

    monkeypatch.setattr(mcp_http_server, "create_app", lambda **_: "the app")
    monkeypatch.setattr(tracing, "start_tracing", start_tracing)
    yield use, started, provider
    remove_logging_handlers()


def test_the_setup_writes_the_log_the_settings_name_and_traces_with_an_endpoint(
    setup_settings, tmp_path
):
    use, started, provider = setup_settings
    use("json", "http://localhost:4318")

    app = app_for_serve_http()

    assert (tmp_path / "sunstone_mcp_http.clef").exists()
    assert started == ["http://localhost:4318"]
    assert isinstance(app, SendTracesOnShutdown)
    assert (app.app, app.tracer_provider) == ("the app", provider)


def test_the_setup_does_not_trace_without_an_endpoint(setup_settings, tmp_path):
    use, started, _ = setup_settings
    use("text", None)

    app = app_for_serve_http()

    assert (tmp_path / "sunstone_mcp_http.log").exists()
    assert started == [] and app == "the app"


@pytest.mark.anyio
async def test_traces_not_yet_sent_go_out_when_the_server_shuts_down():
    provider = FakeProvider()
    seen_at_shutdown: list[bool] = []

    async def inner_app(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return

    incoming = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent: list[str] = []

    async def receive():
        return next(incoming)

    async def send(message):
        sent.append(message["type"])
        seen_at_shutdown.append(provider.shut_down)

    await SendTracesOnShutdown(inner_app, provider)({"type": "lifespan"}, receive, send)

    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    # Not at startup; sent before the server reports that it has shut down.
    assert seen_at_shutdown == [False, True]
