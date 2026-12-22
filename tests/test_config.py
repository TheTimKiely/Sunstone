"""Reading provider billing export settings from config.toml."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from sunstone.config import (
    REPO_ROOT,
    AwsDataExportSettings,
    GcpBillingExportSettings,
    OllamaServer,
    load_aws_data_export_settings,
    load_contract_evaluation_settings,
    load_contract_reading_server,
    load_gcp_billing_export_settings,
)

AWS_SECTION = """
[aws]
profile = ""
bucket = "example-billing-bucket"
prefix = "focus"
export_name = "focus-export"
focus_version = "1.2"
"""

GCP_SECTION = """
[gcp]
query_project = "example-project"
table = "example-project.billing.gcp_billing_export_focus_000000"
maximum_bytes_billed = 1_000_000_000
"""


def write_config(tmp_path: Path, text: str) -> Path:
    config_path = tmp_path / "config.toml"
    config_path.write_text(text, encoding="utf-8")
    return config_path


def test_aws_settings_are_read_and_a_blank_profile_means_the_default_profile(
    tmp_path: Path,
) -> None:
    config_path = write_config(tmp_path, AWS_SECTION)

    assert load_aws_data_export_settings(config_path) == AwsDataExportSettings(
        profile=None,
        bucket="example-billing-bucket",
        prefix="focus",
        export_name="focus-export",
        focus_version="1.2",
    )


def test_a_named_aws_profile_is_kept(tmp_path: Path) -> None:
    config_path = write_config(
        tmp_path, AWS_SECTION.replace('profile = ""', 'profile = "example-profile"')
    )

    assert load_aws_data_export_settings(config_path).profile == "example-profile"


def test_gcp_settings_are_read(tmp_path: Path) -> None:
    config_path = write_config(tmp_path, GCP_SECTION)

    assert load_gcp_billing_export_settings(config_path) == GcpBillingExportSettings(
        query_project="example-project",
        table="example-project.billing.gcp_billing_export_focus_000000",
        maximum_bytes_billed=1_000_000_000,
    )


def test_a_gcp_project_filter_is_optional(tmp_path: Path) -> None:
    assert (
        load_gcp_billing_export_settings(write_config(tmp_path, GCP_SECTION)).sub_account is None
    )

    with_project = write_config(tmp_path, GCP_SECTION + 'sub_account = "example-project"\n')
    assert load_gcp_billing_export_settings(with_project).sub_account == "example-project"

    blank = write_config(tmp_path, GCP_SECTION + 'sub_account = ""\n')
    with pytest.raises(ValueError, match="sub_account"):
        load_gcp_billing_export_settings(blank)


def test_the_tracked_example_file_stays_valid() -> None:
    example_path = REPO_ROOT / "config.example.toml"

    load_aws_data_export_settings(example_path)
    load_gcp_billing_export_settings(example_path)
    load_contract_evaluation_settings(example_path)


def test_a_missing_config_file_says_how_to_create_it(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Copy config.example.toml to config.toml"):
        load_aws_data_export_settings(tmp_path / "config.toml")


@pytest.mark.parametrize(
    ("config_text", "expected_message"),
    [
        pytest.param(GCP_SECTION, "has no [aws] section", id="missing section"),
        pytest.param(
            AWS_SECTION.replace('bucket = "example-billing-bucket"\n', ""),
            "[aws] is missing: bucket",
            id="missing setting",
        ),
        pytest.param(
            AWS_SECTION + 'region = "us-east-1"\n',
            "settings Sunstone does not use: region",
            id="unknown setting",
        ),
        pytest.param(
            AWS_SECTION.replace('"example-billing-bucket"', '"  "'),
            "[aws] bucket must not be blank",
            id="blank setting",
        ),
        pytest.param(
            AWS_SECTION.replace('focus_version = "1.2"', "focus_version = 1.2"),
            "focus_version must be str, not float",
            id="wrong type",
        ),
        pytest.param(AWS_SECTION.replace("[aws]", "[aws"), "is not valid TOML", id="invalid TOML"),
    ],
)
def test_invalid_aws_settings_name_the_problem(
    tmp_path: Path, config_text: str, expected_message: str
) -> None:
    config_path = write_config(tmp_path, config_text)

    with pytest.raises(ValueError, match=re.escape(expected_message)):
        load_aws_data_export_settings(config_path)


@pytest.mark.parametrize(
    ("maximum_bytes_billed_line", "expected_message"),
    [
        pytest.param(
            "max_gb_billed = 5", "[gcp] is missing: maximum_bytes_billed", id="old setting name"
        ),
        pytest.param(
            'maximum_bytes_billed = "1000"', "must be int, not str", id="text instead of a number"
        ),
        pytest.param(
            "maximum_bytes_billed = true", "must be int, not bool", id="true is not a number"
        ),
        pytest.param("maximum_bytes_billed = 0", "must be a positive number of bytes", id="zero"),
    ],
)
def test_invalid_maximum_bytes_billed_is_rejected(
    tmp_path: Path, maximum_bytes_billed_line: str, expected_message: str
) -> None:
    config_path = write_config(
        tmp_path,
        GCP_SECTION.replace("maximum_bytes_billed = 1_000_000_000", maximum_bytes_billed_line),
    )

    with pytest.raises(ValueError, match=re.escape(expected_message)):
        load_gcp_billing_export_settings(config_path)


EVALUATION_SECTION = """
[contract_evaluation]
repetitions = 3
maximum_cost_usd = "1.00"
claude_model = "claude-haiku-5-5"
claude_effort = "medium"
qwen_base_url = "http://localhost:11434"
qwen_model = "qwen3.5:9b"
qwen_context_tokens = 32768
qwen_thinking = false
judge_base_url = "http://localhost:11434"
judge_model = "qwen3.5:9b"
judge_context_tokens = 32768

[[contract_evaluation.prices]]
model = "claude-haiku-5-5"
input_usd_per_million = "0.10"
cache_write_usd_per_million = "0.125"
cache_read_usd_per_million = "0.01"
output_usd_per_million = "0.50"
source_url = "https://example.test/prices"
checked_on = 2026-12-20
"""


def test_contract_evaluation_settings_are_read_with_exact_prices(tmp_path: Path) -> None:
    settings = load_contract_evaluation_settings(write_config(tmp_path, EVALUATION_SECTION))

    assert settings.maximum_cost_usd == Decimal("1.00")
    assert settings.qwen_thinking is False
    assert (settings.judge_base_url, settings.judge_model, settings.judge_context_tokens) == (
        "http://localhost:11434",
        "qwen3.5:9b",
        32768,
    )
    assert settings.prices[0].cache_write_usd_per_million == Decimal("0.125")
    assert settings.prices[0].checked_on == date(2026, 12, 20)


@pytest.mark.parametrize(
    ("old", "new", "expected_message"),
    [
        ("repetitions = 3", "repetitions = 0", "repetitions"),
        ('claude_effort = "medium"', 'claude_effort = "huge"', "claude_effort"),
        ('maximum_cost_usd = "1.00"', 'maximum_cost_usd = "lots"', "maximum_cost_usd"),
        ("qwen_thinking = false", 'qwen_thinking = "no"', "qwen_thinking must be bool"),
        ('judge_model = "qwen3.5:9b"', "", "missing: judge_model"),
        ("judge_context_tokens = 32768", "judge_context_tokens = 0", "judge_context_tokens"),
        (
            'judge_base_url = "http://localhost:11434"',
            'judge_base_url = "localhost:11434"',
            "judge_base_url must start with http",
        ),
        ('output_usd_per_million = "0.50"', "", "missing: output_usd_per_million"),
        ('output_usd_per_million = "0.50"', "output_usd_per_million = 0.5", "output_usd"),
        (
            "checked_on = 2026-12-20",
            "maximum_prompt_tokens = 100_000\nchecked_on = 2026-12-20",
            "every prompt length",
        ),
    ],
)
def test_a_wrong_contract_evaluation_setting_is_named(
    tmp_path: Path, old: str, new: str, expected_message: str
) -> None:
    config_path = write_config(tmp_path, EVALUATION_SECTION.replace(old, new))

    with pytest.raises(ValueError, match=expected_message):
        load_contract_evaluation_settings(config_path)


READING_SECTION = """
[contract_reading]
ollama_base_url = "http://192.0.2.1:11434"
ollama_context_tokens = 32768
ollama_thinking = false
"""


def test_the_contract_reading_server_is_optional(tmp_path: Path) -> None:
    assert load_contract_reading_server(tmp_path / "config.toml") is None
    assert load_contract_reading_server(write_config(tmp_path, AWS_SECTION)) is None
    assert load_contract_reading_server(REPO_ROOT / "config.example.toml") is None


def test_the_contract_reading_server_is_read(tmp_path: Path) -> None:
    assert load_contract_reading_server(write_config(tmp_path, READING_SECTION)) == OllamaServer(
        "http://192.0.2.1:11434", context_tokens=32768, thinking=False
    )


@pytest.mark.parametrize(
    ("old", "new", "expected_message"),
    [
        ("http://", "", "must start with http"),
        ("32768", "0", "ollama_context_tokens must be above zero"),
        ("ollama_thinking = false", "", "ollama_thinking"),
    ],
)
def test_a_wrong_contract_reading_setting_is_named(
    tmp_path: Path, old: str, new: str, expected_message: str
) -> None:
    with pytest.raises(ValueError, match=expected_message):
        load_contract_reading_server(write_config(tmp_path, READING_SECTION.replace(old, new)))
