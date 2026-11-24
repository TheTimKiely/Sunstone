"""Send generated customer emails to the AWS customer email workload, to create real usage.

The workload is API Gateway -> Lambda -> Amazon Bedrock (Claude 3 Haiku) -> SNS, deployed
from src/workloads/Map Customer Email to Function/AWS Impl/. Each email is one POST to the
API, which runs the Lambda once, makes one Bedrock call and publishes one SNS message. The
emails are synthetic; the AWS usage and charges they create are real.

Without --execute the script only shows a plan: how many emails, and their estimated cost.
Two guards keep spending bounded:

- at most MAXIMUM_EMAILS_PER_RUN emails per run, so one mistyped number cannot send thousands
- a monthly budget (monthly_budget_usd in the [aws_workload] section of config.toml): before
  sending, the emails already sent this calendar month are counted from this script's request
  logs, and a run that would take the estimated cost over the budget is refused

Every email sent is written as one line to data/local/aws-workloads/<run id>/requests.jsonl.
New usage reaches the AWS FOCUS export 24 to 48 hours later; then run
`sunstone billing download aws --load` and `sunstone billing check`.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sunstone.config import (
    PROVIDER_CONFIG_PATH,
    REPO_ROOT,
    Settings,
    load_aws_workload_settings,
)
from sunstone.logging_setup import configure_logging

# Named inside the "sunstone" logger hierarchy, because configure_logging attaches the console
# and logs/sunstone.log handlers there; run as a script, __name__ would be "__main__".
logger = logging.getLogger("sunstone.workloads.aws_email_workload")

# Estimated usage cost of one email, before credits. Claude 3 Haiku on Amazon Bedrock costs
# $0.25 per million input tokens and $1.25 per million output tokens
# (https://aws.amazon.com/bedrock/pricing/). One email is about 220 input tokens (the
# Lambda's instructions plus the email) and 100 output tokens (the JSON answer):
# 220 x $0.25 / 1,000,000 + 100 x $1.25 / 1,000,000 = $0.000180. Rounded up to $0.0002 to
# cover Lambda, API Gateway and SNS, which cost far less per call. Long templates cost a
# little more, short ones a little less. The AWS FOCUS export shows the real figure.
ESTIMATED_COST_PER_EMAIL_USD = Decimal("0.0002")
MAXIMUM_EMAILS_PER_RUN = 500
MAXIMUM_CONSECUTIVE_FAILURES = 3  # stop rather than keep paying for calls that fail
DEFAULT_PARALLEL_REQUESTS = 4  # about 2 emails a second at 1.5 to 2 seconds per Bedrock call
MAXIMUM_PARALLEL_REQUESTS = 8
REQUEST_TIMEOUT_SECONDS = 30
DEFAULT_SEED = 20261124  # a fixed seed makes the same --count send the same emails
SAMPLE_EMAILS_PATH = Path(__file__).resolve().parent / "sample_emails.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "local" / "aws-workloads"
REQUEST_LOG_NAME = "requests.jsonl"


@dataclass(frozen=True)
class EmailTemplate:
    template_id: str
    subject: str
    email_content: str


@dataclass(frozen=True)
class RunPlan:
    """What a run would send and cost, and whether the monthly budget allows it."""

    email_count: int
    estimated_cost_usd: Decimal
    emails_sent_this_month: int
    estimated_spent_this_month_usd: Decimal
    monthly_budget_usd: Decimal
    is_within_budget: bool


@dataclass(frozen=True)
class RequestResult:
    """What came back for one email."""

    http_status: int | None  # None when no answer arrived (timeout, network error)
    latency_seconds: float
    request_type: str | None  # Claude's classification, when the call succeeded
    urgency: str | None
    error: str | None

    @property
    def succeeded(self) -> bool:
        return self.http_status == 200


@dataclass(frozen=True)
class RunSummary:
    attempted: int
    succeeded: int
    failed: int
    stopped_early: bool


def load_templates(path: Path = SAMPLE_EMAILS_PATH) -> list[EmailTemplate]:
    """Read the sample email templates."""
    templates = json.loads(path.read_text(encoding="utf-8"))["templates"]
    if not templates:
        raise ValueError(f"{path} has no email templates.")
    return [EmailTemplate(**template) for template in templates]


def choose_emails(templates: list[EmailTemplate], count: int, seed: int) -> list[dict[str, str]]:
    """Pick count emails at random from the templates, each with a random customer ID.

    The same seed and count always give the same emails, so a run can be repeated exactly.
    """
    chooser = random.Random(seed)
    emails = []
    for _ in range(count):
        template = chooser.choice(templates)
        emails.append(
            {
                "template_id": template.template_id,
                "customer_id": f"cust-{chooser.randint(1, 500):03d}",
                "subject": template.subject,
                "email_content": template.email_content,
            }
        )
    return emails


def emails_sent_this_month(output_dir: Path, now: datetime) -> int:
    """Count the emails this script has sent in the current UTC calendar month.

    Every attempted email counts, including failures, because a call can fail after
    Bedrock has already done (and billed) its work.
    """
    month = now.strftime("%Y-%m")
    count = 0
    for log_path in output_dir.glob(f"*/{REQUEST_LOG_NAME}"):
        with log_path.open(encoding="utf-8") as log_file:
            count += sum(1 for line in log_file if json.loads(line)["sent_at"].startswith(month))
    return count


def plan_run(email_count: int, sent_this_month: int, monthly_budget_usd: Decimal) -> RunPlan:
    """Estimate a run's cost and check it against the monthly budget.

    Formula: estimated cost = emails x ESTIMATED_COST_PER_EMAIL_USD. The run is allowed when
    (emails already sent this month + emails in this run) x that cost is within the budget.
    """
    estimated_cost = email_count * ESTIMATED_COST_PER_EMAIL_USD
    estimated_spent = sent_this_month * ESTIMATED_COST_PER_EMAIL_USD
    return RunPlan(
        email_count=email_count,
        estimated_cost_usd=estimated_cost,
        emails_sent_this_month=sent_this_month,
        estimated_spent_this_month_usd=estimated_spent,
        monthly_budget_usd=monthly_budget_usd,
        is_within_budget=estimated_spent + estimated_cost <= monthly_budget_usd,
    )


def send_email(api_url: str, email: dict[str, str]) -> RequestResult:
    """POST one email to the workload's API and read Claude's classification from the answer."""
    body = json.dumps(
        {key: email[key] for key in ("customer_id", "subject", "email_content")}
    ).encode("utf-8")
    request = urllib.request.Request(
        api_url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            answer = json.loads(response.read())
            analysis = answer.get("analysis", {})
            return RequestResult(
                http_status=response.status,
                latency_seconds=time.monotonic() - started,
                request_type=analysis.get("request_type"),
                urgency=analysis.get("urgency"),
                error=None,
            )
    except urllib.error.HTTPError as err:
        # The API answered with an error status; keep its message for the request log.
        return RequestResult(
            http_status=err.code,
            latency_seconds=time.monotonic() - started,
            request_type=None,
            urgency=None,
            error=f"HTTP {err.code}: {err.read().decode('utf-8', 'replace')[:200]}",
        )
    except (urllib.error.URLError, TimeoutError) as err:
        return RequestResult(
            http_status=None,
            latency_seconds=time.monotonic() - started,
            request_type=None,
            urgency=None,
            error=f"{type(err).__name__}: {err}",
        )


def run_workload(
    emails: list[dict[str, str]],
    send: Callable[[dict[str, str]], RequestResult],
    log_path: Path,
    run_id: str,
    parallel: int,
) -> RunSummary:
    """Send the emails, a few at a time, writing one request-log line per email.

    Stops after MAXIMUM_CONSECUTIVE_FAILURES failures in a row: a broken API or a Bedrock
    quota problem would otherwise keep costing money for nothing.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    succeeded = failed = consecutive_failures = 0
    stopped_early = False
    with (
        ThreadPoolExecutor(max_workers=parallel) as executor,
        log_path.open("a", encoding="utf-8") as log_file,
    ):
        for start in range(0, len(emails), parallel):
            batch = emails[start : start + parallel]
            sent_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
            for email, result in zip(batch, executor.map(send, batch), strict=True):
                log_file.write(json.dumps(request_log_line(run_id, sent_at, email, result)) + "\n")
                if result.succeeded:
                    succeeded += 1
                    consecutive_failures = 0
                else:
                    failed += 1
                    consecutive_failures += 1
                    logger.warning(
                        "Email %s (%s) failed: %s",
                        email["template_id"],
                        email["customer_id"],
                        result.error,
                    )
            log_file.flush()
            done = start + len(batch)
            if done % 50 < parallel or done == len(emails):
                logger.info("Sent %d of %d emails (%d failed).", done, len(emails), failed)
            if consecutive_failures >= MAXIMUM_CONSECUTIVE_FAILURES:
                logger.error(
                    "Stopping after %d failures in a row; see %s for the errors.",
                    consecutive_failures,
                    log_path,
                )
                stopped_early = True
                break
    return RunSummary(
        attempted=succeeded + failed,
        succeeded=succeeded,
        failed=failed,
        stopped_early=stopped_early,
    )


def request_log_line(
    run_id: str, sent_at: str, email: dict[str, str], result: RequestResult
) -> dict[str, object]:
    """One request-log record: what was sent, when, and what came back."""
    return {
        "run_id": run_id,
        "sent_at": sent_at,
        "template_id": email["template_id"],
        "customer_id": email["customer_id"],
        **asdict(result),
        "estimated_cost_usd": str(ESTIMATED_COST_PER_EMAIL_USD),
    }


def new_run_id(now: datetime) -> str:
    """A readable run ID that sorts by start time, such as 20261124T180529Z-1a2b3c4d."""
    return now.strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]


def email_count(value: str) -> int:
    """argparse type for --count: a whole number from 1 to MAXIMUM_EMAILS_PER_RUN."""
    count = int(value)
    if not 1 <= count <= MAXIMUM_EMAILS_PER_RUN:
        raise argparse.ArgumentTypeError(
            f"--count must be from 1 to {MAXIMUM_EMAILS_PER_RUN} per run, not {count}."
        )
    return count


def parallel_requests(value: str) -> int:
    """argparse type for --parallel: from 1 to MAXIMUM_PARALLEL_REQUESTS."""
    parallel = int(value)
    if not 1 <= parallel <= MAXIMUM_PARALLEL_REQUESTS:
        raise argparse.ArgumentTypeError(
            f"--parallel must be from 1 to {MAXIMUM_PARALLEL_REQUESTS}, not {parallel}."
        )
    return parallel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--count",
        type=email_count,
        required=True,
        help=f"How many emails to send, 1 to {MAXIMUM_EMAILS_PER_RUN}.",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Send the emails. Without it, only show the plan."
    )
    parser.add_argument(
        "--parallel",
        type=parallel_requests,
        default=DEFAULT_PARALLEL_REQUESTS,
        help=f"Emails sent at the same time (default {DEFAULT_PARALLEL_REQUESTS}).",
    )
    parser.add_argument(
        "--seed", type=int, default=DEFAULT_SEED, help="Random seed for choosing the emails."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROVIDER_CONFIG_PATH,
        help="Settings file with the [aws_workload] section.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Folder for the request logs (default data/local/aws-workloads).",
    )
    arguments = parser.parse_args(argv)

    configure_logging(Settings.from_env().log_dir)
    workload = load_aws_workload_settings(arguments.config)
    now = datetime.now(UTC)
    emails = choose_emails(load_templates(), arguments.count, arguments.seed)
    plan = plan_run(
        arguments.count,
        emails_sent_this_month(arguments.output_dir, now),
        workload.monthly_budget_usd,
    )
    logger.info(
        "Plan: %d emails to %s, estimated %s USD before credits (%s USD each). This month so "
        "far: %d emails, about %s USD, of a %s USD budget.",
        plan.email_count,
        workload.api_url,
        plan.estimated_cost_usd,
        ESTIMATED_COST_PER_EMAIL_USD,
        plan.emails_sent_this_month,
        plan.estimated_spent_this_month_usd,
        plan.monthly_budget_usd,
    )
    if not plan.is_within_budget:
        logger.error(
            "Refused: this run would take the estimated cost this month to %s USD, over the "
            "%s USD budget in %s. Send fewer emails, wait for next month, or raise "
            "monthly_budget_usd.",
            plan.estimated_spent_this_month_usd + plan.estimated_cost_usd,
            plan.monthly_budget_usd,
            arguments.config,
        )
        return 2
    if not arguments.execute:
        logger.info("Plan only; nothing was sent. Add --execute to send the emails.")
        return 0

    run_id = new_run_id(now)
    log_path = arguments.output_dir / run_id / REQUEST_LOG_NAME
    started = time.monotonic()
    logger.info("Run %s: sending %d emails; request log %s.", run_id, len(emails), log_path)
    summary = run_workload(
        emails,
        lambda email: send_email(workload.api_url, email),
        log_path,
        run_id,
        arguments.parallel,
    )
    logger.info(
        "Run %s finished in %.0f seconds: %d sent, %d succeeded, %d failed. Estimated usage "
        "cost %s USD before credits. It reaches the AWS FOCUS export in 24 to 48 hours; then "
        "run: sunstone billing download aws --load",
        run_id,
        time.monotonic() - started,
        summary.attempted,
        summary.succeeded,
        summary.failed,
        summary.attempted * ESTIMATED_COST_PER_EMAIL_USD,
    )
    return 1 if summary.stopped_early else 0


if __name__ == "__main__":
    raise SystemExit(main())
