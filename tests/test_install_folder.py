"""One Sunstone install per company: SUNSTONE_INSTALL_DIR chooses the folder an install's
settings, data and logs live in (docs/separate_installs_plan.md).

The paths are fixed when sunstone.config is imported, so each case runs in a fresh Python
process with its own environment.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sunstone.config import REPO_ROOT

PACKAGE_DIR = REPO_ROOT / "src" / "sunstone"

# Prints every path an install owns, and the shared ones, as JSON.
PRINT_PATHS = """
import json
from sunstone import config, cost_allocation, logging_setup, pricing, tracing
from sunstone.billing import gcp_audit
from sunstone.services import everyday_names, next_steps, reference_documents
from workloads.aws import aws_email_workload
from workloads.gcp import gcp_ai_workload

settings = config.Settings.from_env()
print(json.dumps({
    "install": {
        "log_dir": str(settings.log_dir),
        "provenance_events_path": str(settings.provenance_events_path),
        "raw_data_dir": str(settings.raw_data_dir),
        "prepared_data_dir": str(settings.prepared_data_dir),
        "provider_config": str(config.PROVIDER_CONFIG_PATH),
        "gcp_config": str(config.GCP_CONFIG_PATH),
        "gcp_audit_config": str(gcp_audit.DEFAULT_CONFIG),
        "gcp_workload_config": str(gcp_ai_workload.DEFAULT_CONFIG),
        "allocation_rules": str(cost_allocation.ALLOCATION_RULES_PATH),
        "everyday_names": str(everyday_names.EVERYDAY_NAMES_PATH),
        "mcp_server_settings": str(logging_setup.MCP_SERVER_SETTINGS_PATH),
        "next_steps_settings": str(next_steps.MCP_SERVER_SETTINGS_PATH),
        "tracing_settings": str(tracing.MCP_SERVER_SETTINGS_PATH),
        "local_data": str(config.LOCAL_DATA_DIR),
        "price_root": str(pricing.PRICE_ROOT),
        "aws_workload_output": str(aws_email_workload.DEFAULT_OUTPUT_DIR),
    },
    "shared": {
        "sql_dir": str(settings.sql_dir),
        "token_meters": str(pricing.BINDINGS),
        "glossary": str(reference_documents.GLOSSARY_PATH),
        "data_dictionary": str(reference_documents.DATA_DICTIONARY_PATH),
    },
}))
"""


def run_python(
    code: str, install_dir: Path | None, **variables: str
) -> subprocess.CompletedProcess:
    """Run code in a new Python process with no Sunstone settings but the ones given."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("SUNSTONE_") and name not in {"DATABASE_URL"}
    }
    if install_dir is not None:
        environment["SUNSTONE_INSTALL_DIR"] = str(install_dir)
    environment.update(variables)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=environment,
        cwd=REPO_ROOT,
        check=False,
    )


def paths(install_dir: Path | None) -> dict[str, dict[str, str]]:
    result = run_python(PRINT_PATHS, install_dir)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_without_an_install_folder_every_path_is_where_it_was() -> None:
    found = paths(None)["install"]

    assert found == {
        "log_dir": str(REPO_ROOT / "logs"),
        "provenance_events_path": str(REPO_ROOT / "data" / "provenance" / "events.jsonl"),
        "raw_data_dir": str(REPO_ROOT / "data" / "raw"),
        "prepared_data_dir": str(REPO_ROOT / "data" / "prepared"),
        "provider_config": str(REPO_ROOT / "config.toml"),
        "gcp_config": str(PACKAGE_DIR / "config" / "gcp_config.json"),
        "gcp_audit_config": str(PACKAGE_DIR / "config" / "gcp_config.json"),
        "gcp_workload_config": str(PACKAGE_DIR / "config" / "gcp_config.json"),
        "allocation_rules": str(PACKAGE_DIR / "config" / "allocation_rules.toml"),
        "everyday_names": str(PACKAGE_DIR / "config" / "everyday_names.toml"),
        "mcp_server_settings": str(PACKAGE_DIR / "config" / "mcp_server.toml"),
        "next_steps_settings": str(PACKAGE_DIR / "config" / "mcp_server.toml"),
        "tracing_settings": str(PACKAGE_DIR / "config" / "mcp_server.toml"),
        "local_data": str(REPO_ROOT / "data" / "local"),
        "price_root": str(REPO_ROOT / "data" / "local" / "pricing"),
        "aws_workload_output": str(REPO_ROOT / "data" / "local" / "aws-workloads"),
    }


def test_an_install_folder_holds_every_file_the_install_owns(tmp_path: Path) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()

    found = paths(install_dir)

    outside = {
        name: path
        for name, path in found["install"].items()
        if not Path(path).is_relative_to(install_dir)
    }
    assert outside == {}
    assert found["install"]["everyday_names"] == str(install_dir / "everyday_names.toml")
    assert found["install"]["provider_config"] == str(install_dir / "config.toml")
    assert found["install"]["gcp_config"] == str(install_dir / "gcp_config.json")
    assert found["install"]["log_dir"] == str(install_dir / "logs")


def test_what_every_company_shares_stays_in_the_code(tmp_path: Path) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()

    assert paths(install_dir)["shared"] == paths(None)["shared"]


def test_an_install_folder_that_does_not_exist_stops_sunstone(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-install"

    result = run_python("import sunstone.config", missing)

    assert result.returncode != 0
    assert "SUNSTONE_INSTALL_DIR" in result.stderr
    assert str(missing) in result.stderr


READ_DATABASE_URL = """
from sunstone.config import Settings
settings = Settings.from_env()
print(settings.database_url)
settings.require_database_url()
"""


def test_an_install_folder_without_env_never_uses_the_repository_env(tmp_path: Path) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()

    result = run_python(READ_DATABASE_URL, install_dir)

    assert result.stdout.strip() == "None"
    assert result.returncode != 0
    assert "DATABASE_URL is not set" in result.stderr


def test_the_install_folders_env_supplies_the_database(tmp_path: Path) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()
    (install_dir / ".env").write_text("DATABASE_URL=postgresql://demo-host/demo\n", "utf-8")

    result = run_python(READ_DATABASE_URL, install_dir)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "postgresql://demo-host/demo"


@pytest.mark.parametrize("variable", ["DATABASE_URL", "SUNSTONE_MCP_DATABASE_URL"])
def test_a_terminal_connection_that_differs_from_the_folders_env_stops_sunstone(
    tmp_path: Path, variable: str
) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()
    (install_dir / ".env").write_text(f"{variable}=postgresql://demo-host/demo\n", "utf-8")

    result = run_python(
        READ_DATABASE_URL, install_dir, **{variable: "postgresql://other-host/other"}
    )

    assert result.returncode != 0
    assert variable in result.stderr
    assert str(install_dir / ".env") in result.stderr
    # Connection strings can hold passwords, so neither value is shown.
    assert "demo-host" not in result.stderr
    assert "other-host" not in result.stderr


def test_a_terminal_connection_with_none_in_the_folders_env_stops_sunstone(
    tmp_path: Path,
) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()

    result = run_python(READ_DATABASE_URL, install_dir, DATABASE_URL="postgresql://other/x")

    assert result.returncode != 0
    assert "DATABASE_URL" in result.stderr
    assert "postgresql://other/x" not in result.stderr


def test_a_terminal_connection_equal_to_the_folders_env_is_accepted(tmp_path: Path) -> None:
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()
    (install_dir / ".env").write_text("DATABASE_URL=postgresql://demo-host/demo\n", "utf-8")

    result = run_python(READ_DATABASE_URL, install_dir, DATABASE_URL="postgresql://demo-host/demo")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("code", "file_name"),
    [
        (
            "from sunstone.services.everyday_names import everyday_aliases; everyday_aliases()",
            "everyday_names.toml",
        ),
        (
            "from sunstone.logging_setup import mcp_server_log_format; mcp_server_log_format()",
            "mcp_server.toml",
        ),
        (
            "from sunstone.cost_allocation import read_allocation_rules, ALLOCATION_RULES_PATH;"
            " read_allocation_rules(ALLOCATION_RULES_PATH)",
            "allocation_rules.toml",
        ),
        (
            "from sunstone.config import load_gcp_billing_export_settings;"
            " load_gcp_billing_export_settings()",
            "config.toml",
        ),
        (
            "from sunstone.config import load_aws_data_export_settings;"
            " load_aws_data_export_settings()",
            "config.toml",
        ),
    ],
)
def test_a_missing_settings_file_stops_the_command_and_names_it(
    tmp_path: Path, code: str, file_name: str
) -> None:
    """Never the copy in the code: that would give the demo the real company's settings."""
    install_dir = (tmp_path / "demo").resolve()
    install_dir.mkdir()

    result = run_python(code, install_dir)

    assert result.returncode != 0
    missing = str(install_dir / file_name)
    # Python's own FileNotFoundError shows the path as repr() does, with doubled backslashes.
    assert missing in result.stderr or repr(missing) in result.stderr


# ------------------------------------------------------------------------------------------
# Every screen names its company (SUNSTONE_INSTALL_NAME)
# ------------------------------------------------------------------------------------------


def test_the_install_name_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunstone.config import Settings

    monkeypatch.setenv("SUNSTONE_INSTALL_NAME", "  Demo company ")

    assert Settings.from_env().install_name == "Demo company"


def test_without_an_install_name_titles_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunstone.config import Settings, title_for_install

    monkeypatch.setenv("SUNSTONE_INSTALL_NAME", "")

    assert Settings.from_env().install_name is None
    assert title_for_install("MCP activity", None) == "MCP activity"


def test_a_title_names_the_install() -> None:
    from sunstone.config import title_for_install

    assert title_for_install("MCP activity", "Demo company") == "MCP activity (Demo company)"


def test_traces_from_an_install_folder_have_a_service_of_their_own(tmp_path: Path) -> None:
    from sunstone.tracing import service_name

    assert service_name(None) == "sunstone-mcp"
    assert service_name(tmp_path / "Demo") == "sunstone-mcp-demo"


@pytest.mark.anyio
async def test_the_mcp_server_names_its_company() -> None:
    from fastmcp import Client
    from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY

    from sunstone.adapters.mcp_http_server import create_server
    from sunstone.data_access.in_memory_data import InMemorySunstoneData
    from sunstone.services.getting_started import SERVER_INSTRUCTIONS

    data = InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY)
    server = create_server(data, install_name="Demo company")

    async with Client(server) as client:
        assert client.server_info.name == "Sunstone (Demo company)"
        assert client.instructions.startswith(
            "This Sunstone install holds one company's data: Demo company."
        )
        assert client.instructions.endswith(SERVER_INSTRUCTIONS)
