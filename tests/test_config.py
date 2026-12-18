"""Reading provider billing export settings from config.toml."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sunstone.config import (
    REPO_ROOT,
    AwsDataExportSettings,
    GcpBillingExportSettings,
    load_aws_data_export_settings,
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
