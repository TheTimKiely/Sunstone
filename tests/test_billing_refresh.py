"""`sunstone billing refresh`: which months it downloads, from which providers, and how a
failure of one download leaves the others to run."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from sunstone.billing import refresh
from sunstone.config import load_refresh_settings


@pytest.mark.parametrize(
    ("now", "months"),
    [
        # Until the 10th, last month too: providers still revise it.
        (datetime(2026, 12, 5, 9, tzinfo=UTC), ["2026-11", "2026-12"]),
        (datetime(2026, 12, 10, 23, tzinfo=UTC), ["2026-11", "2026-12"]),
        (datetime(2026, 12, 11, 0, tzinfo=UTC), ["2026-12"]),
        (datetime(2027, 1, 3, tzinfo=UTC), ["2026-12", "2027-01"]),
    ],
)
def test_the_months_to_refresh(now: datetime, months: list[str]) -> None:
    assert refresh.months_to_refresh(now) == months


def test_each_provider_downloads_each_month_and_a_failure_does_not_stop_the_rest() -> None:
    commands: list[list[str]] = []

    def run(command: list[str]) -> int:
        commands.append(command)
        return 1 if command[-1] == "2026-11" and "openai" in command else 0

    results = refresh.refresh_once(("aws", "openai"), datetime(2026, 12, 5, tzinfo=UTC), run=run)

    assert [(r.provider, r.billing_period, r.exit_code) for r in results] == [
        ("aws", "2026-11", 0),
        ("aws", "2026-12", 0),
        ("openai", "2026-11", 1),
        ("openai", "2026-12", 0),
    ]
    assert commands[0][-5:] == ["billing", "download", "aws", "--billing-period", "2026-11"]
    assert not refresh.all_succeeded(results)
    # Exit code 2, nothing to download yet, is not a failure.
    assert refresh.all_succeeded([refresh.DownloadResult("aws", "2026-12", 2)])


def test_the_refresh_settings_name_known_providers(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[refresh]\nproviders = ["aws", "anthropic"]\n', encoding="utf-8")
    assert load_refresh_settings(config).providers == ("aws", "anthropic")

    config.write_text('[refresh]\nproviders = ["aws", "azure"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="azure"):
        load_refresh_settings(config)
