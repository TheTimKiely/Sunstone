"""Sunstone's settings, loaded in one place.

Two sources:

- Environment variables, optionally from .env: the database connection and
  local folders (``Settings``).
- config.toml in the repository root: where each provider's billing export
  lives (``AwsDataExportSettings`` and ``GcpBillingExportSettings``).
  config.example.toml is the tracked template.

Credentials are in neither. AWS uses a named profile and Google Cloud uses
the gcloud application-default login.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LOG_DIR = REPO_ROOT / "logs"
DEFAULT_PROVENANCE_EVENTS_PATH = REPO_ROOT / "data" / "provenance" / "events.jsonl"
# Provider files exactly as downloaded, never changed afterwards.
DEFAULT_RAW_DATA_DIR = REPO_ROOT / "data" / "raw"
# Files derived from the raw files, in the form the loader reads.
DEFAULT_PREPARED_DATA_DIR = REPO_ROOT / "data" / "prepared"
# The UTC download time as it appears in raw file and folder names, such as 20261117T180529Z.
DOWNLOAD_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
PROVIDER_CONFIG_PATH = REPO_ROOT / "config.toml"
# Google Cloud project, Pub/Sub, storage and model settings for the GCP workload,
# the sync gcp commands and the pricing command. Bundled with the package.
GCP_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "gcp_config.json"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sql_dir: Path
    log_dir: Path = DEFAULT_LOG_DIR
    provenance_events_path: Path = DEFAULT_PROVENANCE_EVENTS_PATH
    raw_data_dir: Path = DEFAULT_RAW_DATA_DIR
    prepared_data_dir: Path = DEFAULT_PREPARED_DATA_DIR
    # A second connection, used only by `sunstone mcp serve`, as a role that may only read.
    # The MCP server's run_read_only_query tool runs SQL that an AI model wrote, so it never
    # uses DATABASE_URL, whose role can usually change and drop tables. See docs/MCP_SERVER.md.
    mcp_database_url: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        """Read settings from the environment and .env.

        The SUNSTONE_* folder settings exist mainly so tests can send files to
        a temporary folder instead of the real logs/ and data/ folders.
        """
        # DATA FLOW step 3 (both): .env supplies DATABASE_URL (used at step 8 and 9) and the
        # data folders. config.toml's [aws] and [gcp] sections are read by the loaders below.
        load_dotenv(REPO_ROOT / ".env")
        return cls(
            database_url=os.getenv("DATABASE_URL"),
            sql_dir=_path_from_env("SUNSTONE_SQL_DIR", REPO_ROOT / "sql"),
            log_dir=_path_from_env("SUNSTONE_LOG_DIR", DEFAULT_LOG_DIR),
            provenance_events_path=_path_from_env(
                "SUNSTONE_PROVENANCE_EVENTS_PATH", DEFAULT_PROVENANCE_EVENTS_PATH
            ),
            raw_data_dir=_path_from_env("SUNSTONE_RAW_DATA_DIR", DEFAULT_RAW_DATA_DIR),
            prepared_data_dir=_path_from_env(
                "SUNSTONE_PREPARED_DATA_DIR", DEFAULT_PREPARED_DATA_DIR
            ),
            mcp_database_url=os.getenv("SUNSTONE_MCP_DATABASE_URL"),
        )

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError(
                "DATABASE_URL is not set. Copy .env.example to .env or export DATABASE_URL."
            )
        return self.database_url


def _path_from_env(variable_name: str, default: Path) -> Path:
    """An absolute path from an environment variable, or the default when it is not set."""
    return Path(os.getenv(variable_name, str(default))).expanduser().resolve()


@dataclass(frozen=True)
class AwsDataExportSettings:
    """The AWS Data Exports export to download, from the [aws] section of config.toml.

    AWS Data Exports writes billing data as files to an S3 bucket on a
    schedule, under <prefix>/<export_name>/data/billing_period=YYYY-MM/.
    These values must match the export as it was created in the AWS Billing console.
    """

    profile: str | None  # named AWS profile; None means boto3's default credentials
    bucket: str
    prefix: str  # the export's "S3 path prefix"; may be empty
    export_name: str
    focus_version: str  # FOCUS version of the export's table, recorded with every download


@dataclass(frozen=True)
class GcpBillingExportSettings:
    """The Google Cloud FOCUS billing table to query, from the [gcp] section of config.toml.

    Google Cloud writes billing data to a BigQuery table. BigQuery bills each
    query by the bytes it scans, so maximum_bytes_billed caps what any single
    query may cost.
    """

    query_project: str  # project that runs, and is billed for, the queries
    table: str  # project.dataset.table ID of the FOCUS billing export
    maximum_bytes_billed: int


def load_aws_data_export_settings(
    config_path: Path = PROVIDER_CONFIG_PATH,
) -> AwsDataExportSettings:
    """Read the [aws] section of config.toml, failing fast on any missing or invalid setting."""
    section = _read_config_section(
        config_path,
        "aws",
        expected_types={
            "profile": str,
            "bucket": str,
            "prefix": str,
            "export_name": str,
            "focus_version": str,
        },
        may_be_blank={"profile", "prefix"},
    )
    return AwsDataExportSettings(
        profile=section["profile"] or None,
        bucket=section["bucket"],
        prefix=section["prefix"],
        export_name=section["export_name"],
        focus_version=section["focus_version"],
    )


def load_gcp_billing_export_settings(
    config_path: Path = PROVIDER_CONFIG_PATH,
) -> GcpBillingExportSettings:
    """Read the [gcp] section of config.toml, failing fast on any missing or invalid setting."""
    section = _read_config_section(
        config_path,
        "gcp",
        expected_types={"query_project": str, "table": str, "maximum_bytes_billed": int},
    )
    if section["maximum_bytes_billed"] <= 0:
        raise ValueError(
            f"{config_path} [gcp] maximum_bytes_billed must be a positive number of bytes."
        )
    return GcpBillingExportSettings(
        query_project=section["query_project"],
        table=section["table"],
        maximum_bytes_billed=section["maximum_bytes_billed"],
    )


@dataclass(frozen=True)
class AwsWorkloadSettings:
    """The deployed customer email workload that generated emails go to, from [aws_workload].

    The workload is API Gateway -> Lambda -> Amazon Bedrock -> SNS, described in
    src/workloads/Map Customer Email to Function/AWS Impl/. monthly_budget_usd caps the
    estimated usage cost, before credits, of the emails generated in one calendar month.
    """

    api_url: str  # the API Gateway endpoint that receives one email per POST
    monthly_budget_usd: Decimal


def load_aws_workload_settings(config_path: Path = PROVIDER_CONFIG_PATH) -> AwsWorkloadSettings:
    """Read the [aws_workload] section of config.toml, failing fast on any invalid setting.

    The budget is written as text, such as "5.00", so it is read as an exact Decimal.
    """
    section = _read_config_section(
        config_path,
        "aws_workload",
        expected_types={"api_url": str, "monthly_budget_usd": str},
    )
    if not section["api_url"].startswith("https://"):
        raise ValueError(f"{config_path} [aws_workload] api_url must start with https://.")
    try:
        budget = Decimal(section["monthly_budget_usd"])
    except InvalidOperation as err:
        raise ValueError(
            f'{config_path} [aws_workload] monthly_budget_usd must be an amount such as "5.00".'
        ) from err
    if not budget.is_finite() or budget <= 0:
        raise ValueError(f"{config_path} [aws_workload] monthly_budget_usd must be above zero.")
    return AwsWorkloadSettings(api_url=section["api_url"], monthly_budget_usd=budget)


@dataclass(frozen=True)
class AwsUsageSettings:
    """Where to read AWS usage metrics from, from the [aws_usage] section of config.toml.

    Amazon Bedrock reports its usage (invocations and token counts) to Amazon CloudWatch
    separately in each region, so every region with Bedrock usage is listed here. The AWS
    profile comes from the [aws] section.
    """

    regions: tuple[str, ...]  # such as ("us-east-2",)


def load_aws_usage_settings(config_path: Path = PROVIDER_CONFIG_PATH) -> AwsUsageSettings:
    """Read the [aws_usage] section of config.toml, failing fast on any invalid setting."""
    section = _read_config_section(config_path, "aws_usage", expected_types={"regions": list})
    regions = section["regions"]
    if not regions or not all(isinstance(region, str) and region.strip() for region in regions):
        raise ValueError(
            f'{config_path} [aws_usage] regions must list one or more regions, such as ["us-east-2"].'
        )
    return AwsUsageSettings(regions=tuple(regions))


def _read_config_section(
    config_path: Path,
    section_name: str,
    expected_types: dict[str, type],
    may_be_blank: set[str] | None = None,
) -> dict[str, Any]:
    """Read one [section] of config.toml.

    Every expected setting must be present with the expected type, and text
    settings must not be blank unless listed in may_be_blank. Unknown settings
    are rejected too, so a misspelled key cannot be silently ignored.
    """
    may_be_blank = may_be_blank or set()
    if not config_path.exists():
        raise FileNotFoundError(
            f"Missing {config_path}. Copy config.example.toml to config.toml in the "
            "repository root and fill in your own values."
        )
    try:
        # utf-8-sig also accepts a file saved with a byte-order mark by a Windows editor.
        config = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"{config_path} is not valid TOML: {err}") from err
    if section_name not in config:
        raise ValueError(
            f"{config_path} has no [{section_name}] section; see config.example.toml."
        )

    section = config[section_name]
    missing_keys = sorted(set(expected_types) - set(section))
    if missing_keys:
        raise ValueError(
            f"{config_path} [{section_name}] is missing: {', '.join(missing_keys)}; see config.example.toml."
        )
    unknown_keys = sorted(set(section) - set(expected_types))
    if unknown_keys:
        raise ValueError(
            f"{config_path} [{section_name}] has settings Sunstone does not use: {', '.join(unknown_keys)}; "
            "check their spelling against config.example.toml."
        )
    for key, expected_type in expected_types.items():
        value = section[key]
        # TOML true/false load as bool, which Python also counts as an int, so reject bool explicitly.
        if isinstance(value, bool) or not isinstance(value, expected_type):
            raise ValueError(
                f"{config_path} [{section_name}] {key} must be {expected_type.__name__}, "
                f"not {type(value).__name__}."
            )
        if expected_type is str and key not in may_be_blank and not value.strip():
            raise ValueError(f"{config_path} [{section_name}] {key} must not be blank.")

    logger.debug("Read the [%s] settings from %s.", section_name, config_path)
    return section
