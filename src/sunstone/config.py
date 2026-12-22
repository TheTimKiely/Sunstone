"""Sunstone's settings, loaded in one place.

Two sources:

- Environment variables, optionally from .env: the database connection and
  local folders (``Settings``).
- config.toml: where each provider's billing export lives
  (``AwsDataExportSettings`` and ``GcpBillingExportSettings``).
  config.example.toml is the tracked template.

Both, with the data and logs folders and the company's own settings files, belong to an
install. SUNSTONE_INSTALL_DIR names the install's folder; when it is not set, the install is
the repository itself, as it always was (docs/separate_installs_plan.md).

Credentials are in neither. AWS uses a named profile and Google Cloud uses
the gcloud application-default login.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_DIR_VARIABLE = "SUNSTONE_INSTALL_DIR"
# Settings files bundled with the code: the repository install's own copies.
PACKAGE_SETTINGS_DIR = Path(__file__).resolve().parent / "config"


def _install_dir_from_env() -> Path | None:
    """The install folder SUNSTONE_INSTALL_DIR names, or None for the repository install.

    Read once, when this module is imported: an install is chosen when a program starts
    (by its launcher or dekit.yaml), never from .env, whose location depends on it.
    """
    value = os.getenv(INSTALL_DIR_VARIABLE, "").strip()
    if not value:
        return None
    install_dir = Path(value).expanduser().resolve()
    if not install_dir.is_dir():
        raise RuntimeError(
            f"{INSTALL_DIR_VARIABLE} names a folder that does not exist: {install_dir}"
        )
    return install_dir


# The install folder, or None when this process serves the repository install.
INSTALL_DIR = _install_dir_from_env()
# Where this install keeps .env, config.toml, data/ and logs/.
INSTALL_ROOT = INSTALL_DIR or REPO_ROOT
# Where this install keeps its company's settings files: allocation_rules.toml,
# everyday_names.toml, mcp_server.toml and gcp_config.json. An install folder holds its own
# and never falls back to the code's copies, which describe the repository install's company.
INSTALL_SETTINGS_DIR = INSTALL_DIR or PACKAGE_SETTINGS_DIR

DEFAULT_LOG_DIR = INSTALL_ROOT / "logs"
DEFAULT_PROVENANCE_EVENTS_PATH = INSTALL_ROOT / "data" / "provenance" / "events.jsonl"
# Provider files exactly as downloaded, never changed afterwards.
DEFAULT_RAW_DATA_DIR = INSTALL_ROOT / "data" / "raw"
# Files derived from the raw files, in the form the loader reads.
DEFAULT_PREPARED_DATA_DIR = INSTALL_ROOT / "data" / "prepared"
# Workload request logs, billing and usage audits, and price snapshots.
LOCAL_DATA_DIR = INSTALL_ROOT / "data" / "local"
# The UTC download time as it appears in raw file and folder names, such as 20261117T180529Z.
DOWNLOAD_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
PROVIDER_CONFIG_PATH = INSTALL_ROOT / "config.toml"
# Google Cloud project, Pub/Sub, storage and model settings for the GCP workload,
# the sync gcp commands and the pricing command.
GCP_CONFIG_PATH = INSTALL_SETTINGS_DIR / "gcp_config.json"
# Database connections. In an install folder they come only from the folder's .env.
CONNECTION_VARIABLES = ("DATABASE_URL", "SUNSTONE_MCP_DATABASE_URL")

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
    # The company this install serves, as every screen names it, such as "Demo company".
    # None for an install with no name: the screens then look as they always did.
    install_name: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        """Read settings from the environment and .env.

        The SUNSTONE_* folder settings exist mainly so tests can send files to
        a temporary folder instead of the real logs/ and data/ folders.
        """
        # DATA FLOW step 3 (both): .env supplies DATABASE_URL (used at step 8 and 9) and the
        # data folders. config.toml's [aws] and [gcp] sections are read by the loaders below.
        _load_env_file()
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
            install_name=os.getenv("SUNSTONE_INSTALL_NAME", "").strip() or None,
        )

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError(
                f"DATABASE_URL is not set. Copy .env.example to {INSTALL_ROOT / '.env'}"
                + (" and fill it in." if INSTALL_DIR else " or export DATABASE_URL.")
            )
        return self.database_url


def title_for_install(title: str, install_name: str | None) -> str:
    """A screen's title, naming the install's company when it has a name."""
    return f"{title} ({install_name})" if install_name else title


def _load_env_file() -> None:
    """Load the install's .env into the environment.

    For the repository install, a variable already set in the environment wins, as usual. In
    an install folder, a database connection already set in the environment must equal the
    folder's: otherwise a terminal left set up for one company would open another company's
    database.
    """
    env_path = INSTALL_ROOT / ".env"
    if INSTALL_DIR is not None:
        file_values = dotenv_values(env_path) if env_path.exists() else {}
        for name in CONNECTION_VARIABLES:
            in_environment = os.getenv(name)
            if in_environment is not None and in_environment != file_values.get(name):
                # Neither value is shown: connection strings can hold passwords.
                raise RuntimeError(
                    f"{name} is set in this terminal and is not the same as in {env_path}. "
                    f"An install folder takes its database only from its own .env. Clear it "
                    f"with Remove-Item Env:{name}, then run the command again."
                )
    load_dotenv(env_path)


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
    # Only this FOCUS SubAccountId (Google Cloud project), or None for every project. Downloads
    # of a month must keep the same filter: it is part of the source name the load replaces.
    sub_account: str | None = None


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
        optional_types={"sub_account": str},
    )
    if section["maximum_bytes_billed"] <= 0:
        raise ValueError(
            f"{config_path} [gcp] maximum_bytes_billed must be a positive number of bytes."
        )
    return GcpBillingExportSettings(
        query_project=section["query_project"],
        table=section["table"],
        maximum_bytes_billed=section["maximum_bytes_billed"],
        sub_account=section.get("sub_account"),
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


@dataclass(frozen=True)
class OpenAiSettings:
    """The OpenAI organization whose costs are read, from the [openai] section of config.toml.

    OpenAI's API cannot look up the organization's ID, which FOCUS records as the
    BillingAccountId, so it is set here. The Admin key comes from OPENAI_ADMIN_KEY in .env.
    """

    organization_id: str


def load_openai_settings(config_path: Path = PROVIDER_CONFIG_PATH) -> OpenAiSettings:
    """Read the [openai] section of config.toml, failing fast on a missing or invalid setting."""
    section = _read_config_section(config_path, "openai", expected_types={"organization_id": str})
    if not section["organization_id"].startswith("org-"):
        raise ValueError(
            f"{config_path} [openai] organization_id must be OpenAI's organization ID, which "
            "starts with org-."
        )
    return OpenAiSettings(organization_id=section["organization_id"])


# The providers `sunstone billing refresh` can download, each with its own
# `sunstone billing download <provider>` command.
REFRESHABLE_PROVIDERS = ("aws", "gcp", "anthropic", "openai")


@dataclass(frozen=True)
class RefreshSettings:
    """Which providers `sunstone billing refresh` downloads, from the [refresh] section of
    config.toml. Each provider needs its own section ([aws], [gcp], [openai]) or key."""

    providers: tuple[str, ...]


def load_refresh_settings(config_path: Path = PROVIDER_CONFIG_PATH) -> RefreshSettings:
    """Read the [refresh] section of config.toml, failing fast on an unknown provider."""
    section = _read_config_section(config_path, "refresh", expected_types={"providers": list})
    providers = section["providers"]
    unknown = [p for p in providers if p not in REFRESHABLE_PROVIDERS]
    if not providers or unknown:
        raise ValueError(
            f"{config_path} [refresh] providers must list one or more of "
            f"{', '.join(REFRESHABLE_PROVIDERS)}"
            + (f"; unknown: {', '.join(map(str, unknown))}" if unknown else "")
            + "."
        )
    return RefreshSettings(providers=tuple(providers))


@dataclass(frozen=True)
class ModelTokenPrice:
    """What a provider charges for a model's tokens, in USD per million, from one
    [[contract_evaluation.prices]] entry: the prices, where they were read, and when."""

    model: str
    input_usd_per_million: Decimal
    cache_write_usd_per_million: Decimal
    cache_read_usd_per_million: Decimal
    output_usd_per_million: Decimal
    maximum_prompt_tokens: int | None  # applies to prompts up to this long; None: any length
    source_url: str
    checked_on: date


@dataclass(frozen=True)
class ContractEvaluationSettings:
    """The models `sunstone contract evaluate` can run, from [contract_evaluation]."""

    repetitions: int  # times each case is extracted, because answers vary
    maximum_cost_usd: Decimal  # one run's limit
    claude_model: str
    claude_effort: str  # how much Claude thinks before it answers
    qwen_base_url: str  # the Ollama server
    qwen_model: str
    qwen_context_tokens: int  # room for the prompt and the answer together
    qwen_thinking: bool
    # The judge: the model that says what a differently worded name or unit means.
    judge_base_url: str  # its Ollama server
    judge_model: str
    judge_context_tokens: int  # room for the contract, the question and the answer
    prices: tuple[ModelTokenPrice, ...]


@dataclass(frozen=True)
class OllamaServer:
    """An Ollama server that models are asked on, and how they are asked."""

    base_url: str
    context_tokens: int  # room for the prompt and the answer together
    thinking: bool


def load_contract_reading_server(config_path: Path = PROVIDER_CONFIG_PATH) -> OllamaServer | None:
    """The company's own server for reading contracts, from the optional [contract_reading]
    section of config.toml. None when there is no such section or no config.toml: the Claude API
    needs neither."""
    try:
        section = _read_config_section(
            config_path,
            "contract_reading",
            expected_types={
                "ollama_base_url": str,
                "ollama_context_tokens": int,
                "ollama_thinking": bool,
            },
        )
    except (FileNotFoundError, MissingSectionError):
        return None
    where = f"{config_path} [contract_reading]"
    if not section["ollama_base_url"].startswith(("http://", "https://")):
        raise ValueError(f"{where} ollama_base_url must start with http:// or https://.")
    if section["ollama_context_tokens"] <= 0:
        raise ValueError(f"{where} ollama_context_tokens must be above zero.")
    return OllamaServer(
        base_url=section["ollama_base_url"],
        context_tokens=section["ollama_context_tokens"],
        thinking=section["ollama_thinking"],
    )


CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def load_contract_evaluation_settings(
    config_path: Path = PROVIDER_CONFIG_PATH,
) -> ContractEvaluationSettings:
    """Read the [contract_evaluation] section of config.toml, failing fast on any invalid
    setting. Amounts are written as text, such as "0.10", so they are read exactly."""
    section = _read_config_section(
        config_path,
        "contract_evaluation",
        expected_types={
            "repetitions": int,
            "maximum_cost_usd": str,
            "claude_model": str,
            "claude_effort": str,
            "qwen_base_url": str,
            "qwen_model": str,
            "qwen_context_tokens": int,
            "qwen_thinking": bool,
            "judge_base_url": str,
            "judge_model": str,
            "judge_context_tokens": int,
            "prices": list,
        },
    )
    where = f"{config_path} [contract_evaluation]"
    for key in ("repetitions", "qwen_context_tokens", "judge_context_tokens"):
        if section[key] <= 0:
            raise ValueError(f"{where} {key} must be above zero.")
    if section["claude_effort"] not in CLAUDE_EFFORT_LEVELS:
        raise ValueError(f"{where} claude_effort must be {', '.join(CLAUDE_EFFORT_LEVELS)}.")
    for key in ("qwen_base_url", "judge_base_url"):
        if not section[key].startswith(("http://", "https://")):
            raise ValueError(f"{where} {key} must start with http:// or https://.")
    maximum_cost_usd = _usd_amount(section["maximum_cost_usd"], f"{where} maximum_cost_usd")
    prices = tuple(
        _model_token_price(entry, f"{where} prices[{index}]")
        for index, entry in enumerate(section["prices"])
    )
    for model in {price.model for price in prices}:
        if sum(p.model == model and p.maximum_prompt_tokens is None for p in prices) != 1:
            raise ValueError(
                f"{where} prices must have exactly one entry for {model} without "
                "maximum_prompt_tokens, so that every prompt length has a price."
            )
    return ContractEvaluationSettings(
        **(section | {"maximum_cost_usd": maximum_cost_usd, "prices": prices})
    )


def _model_token_price(entry: Any, where: str) -> ModelTokenPrice:
    if not isinstance(entry, dict):
        raise ValueError(f"{where} must be a [[contract_evaluation.prices]] table.")
    amounts = (
        "input_usd_per_million",
        "cache_write_usd_per_million",
        "cache_read_usd_per_million",
        "output_usd_per_million",
    )
    _check_settings(
        entry,
        where,
        expected_types={
            "model": str,
            **dict.fromkeys(amounts, str),
            "source_url": str,
            "checked_on": date,
        },
        may_be_blank=set(),
        optional_types={"maximum_prompt_tokens": int},
    )
    exact_amounts = {key: _usd_amount(entry[key], f"{where} {key}") for key in amounts}
    return ModelTokenPrice(**({"maximum_prompt_tokens": None} | entry | exact_amounts))


def _usd_amount(text: str, where: str) -> Decimal:
    try:
        amount = Decimal(text)
    except InvalidOperation as err:
        raise ValueError(f'{where} must be an amount such as "1.00".') from err
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{where} must be zero or more.")
    return amount


class MissingSectionError(ValueError):
    """config.toml does not have this section."""


def _read_config_section(
    config_path: Path,
    section_name: str,
    expected_types: dict[str, type],
    may_be_blank: set[str] | None = None,
    optional_types: dict[str, type] | None = None,
) -> dict[str, Any]:
    """Read one [section] of config.toml.

    Every expected setting must be present with the expected type, and text
    settings must not be blank unless listed in may_be_blank. Settings in
    optional_types may be left out; when present they are checked the same way.
    Unknown settings are rejected too, so a misspelled key cannot be silently ignored.
    """
    may_be_blank = may_be_blank or set()
    optional_types = optional_types or {}
    if not config_path.exists():
        raise FileNotFoundError(
            f"Missing {config_path}. Copy config.example.toml to config.toml in "
            f"{config_path.parent} and fill in your own values."
        )
    try:
        # utf-8-sig also accepts a file saved with a byte-order mark by a Windows editor.
        config = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"{config_path} is not valid TOML: {err}") from err
    if section_name not in config:
        raise MissingSectionError(
            f"{config_path} has no [{section_name}] section; see config.example.toml."
        )

    section = config[section_name]
    _check_settings(
        section, f"{config_path} [{section_name}]", expected_types, may_be_blank, optional_types
    )
    logger.debug("Read the [%s] settings from %s.", section_name, config_path)
    return section


def _check_settings(
    section: dict[str, Any],
    where: str,
    expected_types: dict[str, type],
    may_be_blank: set[str],
    optional_types: dict[str, type],
) -> None:
    """Raise ValueError, saying where the settings are, for a missing, unknown, blank or
    wrongly typed setting."""
    missing_keys = sorted(set(expected_types) - set(section))
    if missing_keys:
        raise ValueError(
            f"{where} is missing: {', '.join(missing_keys)}; see config.example.toml."
        )
    unknown_keys = sorted(set(section) - set(expected_types) - set(optional_types))
    if unknown_keys:
        raise ValueError(
            f"{where} has settings Sunstone does not use: {', '.join(unknown_keys)}; "
            "check their spelling against config.example.toml."
        )
    present_types = {**expected_types, **{k: t for k, t in optional_types.items() if k in section}}
    for key, expected_type in present_types.items():
        value = section[key]
        # TOML true/false load as bool, which Python also counts as an int, so a bool is
        # accepted only where one is expected.
        unexpected_bool = isinstance(value, bool) and expected_type is not bool
        if unexpected_bool or not isinstance(value, expected_type):
            raise ValueError(
                f"{where} {key} must be {expected_type.__name__}, not {type(value).__name__}."
            )
        if expected_type is str and key not in may_be_blank and not value.strip():
            raise ValueError(f"{where} {key} must not be blank.")
