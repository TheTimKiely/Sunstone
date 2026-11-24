"""The AWS email generator, tested against a fake API: nothing is sent to AWS."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from workloads.aws import aws_email_workload as workload

NOVEMBER = datetime(2026, 11, 24, 12, tzinfo=UTC)


def answered(request_type: str = "refund") -> workload.RequestResult:
    return workload.RequestResult(
        http_status=200,
        latency_seconds=1.5,
        request_type=request_type,
        urgency="high",
        error=None,
    )


FAILED = workload.RequestResult(
    http_status=500, latency_seconds=0.2, request_type=None, urgency=None, error="HTTP 500"
)


def write_config(tmp_path: Path, budget: str = "5.00") -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        "[aws_workload]\n"
        'api_url = "https://example.execute-api.us-east-2.amazonaws.com/emails"\n'
        f'monthly_budget_usd = "{budget}"\n',
        encoding="utf-8",
    )
    return config


def test_the_twenty_sample_emails_load_with_distinct_ids():
    templates = workload.load_templates()

    assert len(templates) == 20
    assert len({template.template_id for template in templates}) == 20


def test_the_same_seed_chooses_the_same_emails():
    templates = workload.load_templates()

    first = workload.choose_emails(templates, 10, seed=7)
    again = workload.choose_emails(templates, 10, seed=7)
    other = workload.choose_emails(templates, 10, seed=8)

    assert first == again
    assert first != other
    assert all(email["customer_id"].startswith("cust-") for email in first)


def test_the_plan_estimates_the_cost_and_checks_the_monthly_budget():
    # 500 emails x $0.0002 = $0.10; with 24,000 already sent ($4.80) that makes $4.90.
    allowed = workload.plan_run(500, sent_this_month=24_000, monthly_budget_usd=Decimal("5.00"))
    refused = workload.plan_run(500, sent_this_month=24_600, monthly_budget_usd=Decimal("5.00"))

    assert allowed.estimated_cost_usd == Decimal("0.1000")
    assert allowed.estimated_spent_this_month_usd == Decimal("4.8000")
    assert allowed.is_within_budget
    assert not refused.is_within_budget  # $4.92 + $0.10 = $5.02


def test_only_this_months_emails_count_towards_the_budget(tmp_path):
    log = tmp_path / "20261124T000000Z-abcd1234" / workload.REQUEST_LOG_NAME
    log.parent.mkdir()
    log.write_text(
        "\n".join(
            json.dumps({"sent_at": sent_at})
            for sent_at in ("2026-10-31T23:59:59Z", "2026-11-01T00:00:00Z", "2026-11-24T10:00:00Z")
        )
        + "\n",
        encoding="utf-8",
    )

    assert workload.emails_sent_this_month(tmp_path, NOVEMBER) == 2


def test_every_email_is_logged_with_what_came_back(tmp_path):
    emails = workload.choose_emails(workload.load_templates(), 5, seed=1)
    log_path = tmp_path / "run" / workload.REQUEST_LOG_NAME

    summary = workload.run_workload(emails, lambda email: answered(), log_path, "run", parallel=2)

    assert summary == workload.RunSummary(attempted=5, succeeded=5, failed=0, stopped_early=False)
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [line["customer_id"] for line in lines] == [email["customer_id"] for email in emails]
    assert lines[0]["request_type"] == "refund"
    assert lines[0]["http_status"] == 200
    assert lines[0]["estimated_cost_usd"] == "0.0002"


def test_the_run_stops_after_three_failures_in_a_row(tmp_path):
    emails = workload.choose_emails(workload.load_templates(), 20, seed=1)

    summary = workload.run_workload(
        emails, lambda email: FAILED, tmp_path / "run" / "requests.jsonl", "run", parallel=1
    )

    assert summary == workload.RunSummary(attempted=3, succeeded=0, failed=3, stopped_early=True)


def test_a_success_resets_the_count_of_failures_in_a_row(tmp_path):
    emails = workload.choose_emails(workload.load_templates(), 6, seed=1)
    results = iter([FAILED, FAILED, answered(), FAILED, FAILED, answered()])

    summary = workload.run_workload(
        emails, lambda email: next(results), tmp_path / "run" / "requests.jsonl", "run", 1
    )

    assert summary.attempted == 6 and not summary.stopped_early


def test_without_execute_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(
        workload, "send_email", lambda *args: pytest.fail("nothing may be sent without --execute")
    )

    exit_code = workload.main(
        ["--count", "10", "--config", str(write_config(tmp_path)), "--output-dir", str(tmp_path)]
    )

    assert exit_code == 0
    assert not list(tmp_path.glob(f"*/{workload.REQUEST_LOG_NAME}"))


def test_execute_sends_and_logs_each_email(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    sent = []
    monkeypatch.setattr(
        workload, "send_email", lambda api_url, email: sent.append(api_url) or answered()
    )

    exit_code = workload.main(
        [
            "--count",
            "4",
            "--execute",
            "--config",
            str(write_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "runs"),
        ]
    )

    assert exit_code == 0
    assert sent == ["https://example.execute-api.us-east-2.amazonaws.com/emails"] * 4
    [log_path] = (tmp_path / "runs").glob(f"*/{workload.REQUEST_LOG_NAME}")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 4


def test_a_run_over_the_monthly_budget_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(workload, "send_email", lambda *args: pytest.fail("over budget"))

    # 500 emails x $0.0002 = $0.10, over a $0.05 budget.
    exit_code = workload.main(
        [
            "--count",
            "500",
            "--execute",
            "--config",
            str(write_config(tmp_path, budget="0.05")),
            "--output-dir",
            str(tmp_path),
        ]
    )

    assert exit_code == 2


@pytest.mark.parametrize("count", ["0", "501"])
def test_count_is_capped_per_run(count):
    with pytest.raises(SystemExit):
        workload.main(["--count", count])
