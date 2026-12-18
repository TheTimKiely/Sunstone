"""`sunstone billing refresh`: download and load the months providers may still change, for
every provider listed in the [refresh] section of config.toml, and with --every-hours, again
and again. dekit runs it as a service in each install (install_template/dekit.yaml).

Each download runs as its own `sunstone billing download <provider>` process, so it does
exactly what the command does by hand, records its own provenance, and a failure of one
provider or month leaves the others to run. An unchanged month is not saved again.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

logger = logging.getLogger(__name__)

# Until this day of the month, last month is downloaded too: providers still revise a month
# after it ends (Anthropic until about the 7th; AWS and Google Cloud until the invoice).
LAST_MONTH_UNTIL_DAY = 10
# `sunstone billing download` exit codes that are not failures: success or unchanged, and
# nothing to download yet (cli.NOTHING_TO_DOWNLOAD_EXIT_CODE).
SUCCESS_EXIT_CODES = (0, 2)

Run = Callable[[list[str]], int]  # runs one command and returns its exit code


@dataclass(frozen=True)
class DownloadResult:
    provider: str
    billing_period: str
    exit_code: int


def months_to_refresh(now: datetime) -> list[str]:
    """The billing months to download, oldest first: the current month (UTC), and last month
    until the LAST_MONTH_UNTIL_DAY-th."""
    today = now.astimezone(UTC)
    current = today.strftime("%Y-%m")
    if today.day > LAST_MONTH_UNTIL_DAY:
        return [current]
    last_month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    return [last_month, current]


def download_command(provider: str, billing_period: str) -> list[str]:
    """The `sunstone billing download` command for one provider and month, run with the same
    Python as this process."""
    return [
        sys.executable,
        "-m",
        "sunstone",
        "billing",
        "download",
        provider,
        "--billing-period",
        billing_period,
    ]


def run_command(command: list[str]) -> int:
    """Run a command, its output going to this process's output, and return its exit code."""
    return subprocess.run(command, check=False).returncode


def refresh_once(
    providers: Sequence[str], now: datetime, *, run: Run = run_command
) -> list[DownloadResult]:
    """Download every month to refresh from every provider, one after another."""
    months = months_to_refresh(now)
    logger.info("Refreshing billing months %s from %s.", ", ".join(months), ", ".join(providers))
    results = []
    for provider in providers:
        for billing_period in months:
            exit_code = run(download_command(provider, billing_period))
            results.append(DownloadResult(provider, billing_period, exit_code))
            if exit_code not in SUCCESS_EXIT_CODES:
                logger.error(
                    "Downloading %s billing period %s failed (exit code %s); the refresh "
                    "goes on with the rest. Its error is above.",
                    provider,
                    billing_period,
                    exit_code,
                )
    failed = [r for r in results if r.exit_code not in SUCCESS_EXIT_CODES]
    logger.info("Refresh finished: %s downloads, %s failed.", len(results), len(failed))
    return results


def all_succeeded(results: Sequence[DownloadResult]) -> bool:
    return all(result.exit_code in SUCCESS_EXIT_CODES for result in results)


def refresh_every(
    providers: Sequence[str],
    every: timedelta,
    *,
    run: Run = run_command,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Refresh now, then again each time `every` has passed since the last refresh began.
    Runs until stopped; a failed download is logged and tried again next time."""
    while True:
        started = time.monotonic()
        refresh_once(providers, datetime.now(UTC), run=run)
        wait = max(0.0, every.total_seconds() - (time.monotonic() - started))
        next_run = datetime.now(UTC) + timedelta(seconds=wait)
        logger.info("Next refresh at %s.", next_run.strftime("%Y-%m-%d %H:%M UTC"))
        sleep(wait)
