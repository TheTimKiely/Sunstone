"""The billing status check: is each loaded billing month current, complete and invoiced?"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from focus_fixtures import cost_row
from typer.testing import CliRunner

from sunstone import billing_status as bs
from sunstone import cli
from sunstone.config import Settings
from sunstone.focus_dataset import focus_csv_bytes

NOVEMBER_END = datetime(2026, 12, 1, tzinfo=UTC)


def charge(**changes: str) -> dict[str, str]:
    """One charge with the snake_case keys summarize_charges reads."""
    row = {
        "billing_currency": "USD",
        "billed_cost": "1.00",
        "charge_period_start": "2026-11-02T00:00:00Z",
        "charge_period_end": "2026-11-03T00:00:00Z",
        "billing_period_end": "2026-12-01T00:00:00Z",
        "invoice_id": "",
    }
    row.update(changes)
    return row


# --- Status ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "now,invoice_ids,expected",
    [
        (datetime(2026, 11, 24, tzinfo=UTC), ["", ""], bs.OPEN),
        (datetime(2026, 12, 3, tzinfo=UTC), ["", ""], bs.AWAITING_INVOICE),
        (datetime(2026, 12, 3, tzinfo=UTC), ["inv-1", ""], bs.AWAITING_INVOICE),
        (datetime(2026, 12, 3, tzinfo=UTC), ["inv-1", "inv-1"], bs.INVOICED),
    ],
)
def test_a_month_is_open_then_awaiting_invoice_then_invoiced(now, invoice_ids, expected):
    charges = bs.summarize_charges([charge(invoice_id=invoice) for invoice in invoice_ids])

    assert bs.billing_month_status(charges, now) == expected


def test_a_month_with_no_rows_has_no_charges():
    assert bs.billing_month_status(bs.summarize_charges([]), NOVEMBER_END) == bs.NO_CHARGES


def test_summary_totals_billed_cost_per_currency_and_finds_the_latest_charge():
    charges = bs.summarize_charges(
        [
            charge(billed_cost="1.25", charge_period_end="2026-11-24T08:00:00Z"),
            charge(billed_cost="-0.25"),  # a credit
            charge(billing_currency="EUR", billed_cost="2.00", invoice_id="inv-1"),
        ]
    )

    assert charges.billed_cost_by_currency == {"EUR": Decimal("2.00"), "USD": Decimal("1.00")}
    assert charges.data_through == datetime(2026, 11, 24, 8, tzinfo=UTC)
    assert charges.invoiced_row_count == 1
    assert charges.charge_days == frozenset({date(2026, 11, 2)})


# --- Days without charges -------------------------------------------------------------------


def test_days_without_charges_run_up_to_the_latest_charge():
    charge_days = frozenset({date(2026, 11, 1), date(2026, 11, 3)})

    # Charges up to 08:00 on the 4th cover part of the 4th, so the 4th counts.
    missing = bs.days_without_charges("2026-11", charge_days, datetime(2026, 11, 4, 8, tzinfo=UTC))

    assert missing == [date(2026, 11, 2), date(2026, 11, 4)]


def test_a_charge_period_ending_at_midnight_does_not_cover_the_next_day():
    missing = bs.days_without_charges(
        "2026-11", frozenset({date(2026, 11, 1)}), datetime(2026, 11, 2, tzinfo=UTC)
    )

    assert missing == []


def test_days_without_charges_stop_at_the_end_of_the_month():
    every_day = frozenset(date(2026, 2, day) for day in range(1, 29))

    assert bs.days_without_charges("2026-02", every_day, datetime(2026, 3, 5, tzinfo=UTC)) == []
    assert bs.days_without_charges("2026-02", frozenset(), None) == []


# --- Comparing the load with its record, its file and the newest download ---------------------


def loaded_month(**changes) -> bs.LoadedMonth:
    values = {
        "provider": "gcp",
        "source_system": "gcp-focus:table:project=p",
        "billing_period": "2026-11",
        "loaded_file_name": "gcp-focus_2026-11_20261110T000000Z.csv",
        "loaded_file_sha256": "a" * 64,
        "loaded_record_count": 1,
        "loaded_at": datetime(2026, 11, 20, tzinfo=UTC),
        "charges": bs.summarize_charges([charge()]),
    }
    values.update(changes)
    return bs.LoadedMonth(**values)


def test_rows_that_no_longer_match_the_load_record_need_attention():
    assert bs.load_record_findings(loaded_month())[0].level == bs.OK
    [finding] = bs.load_record_findings(loaded_month(loaded_record_count=2))

    assert finding.level == bs.ATTENTION
    assert "PostgreSQL has 1 rows" in finding.message


def test_a_file_with_different_rows_or_billed_cost_needs_attention():
    loaded = loaded_month()
    same = bs.summarize_charges([charge()])
    different = bs.summarize_charges([charge(), charge(billed_cost="2.00")])

    assert [f.level for f in bs.file_comparison_findings(loaded, same, "f.csv")] == [bs.OK]
    findings = bs.file_comparison_findings(loaded, different, "f.csv")
    assert [f.level for f in findings] == [bs.ATTENTION, bs.ATTENTION]
    assert "BilledCost differs: USD 3.00 in f.csv, USD 1.00 in PostgreSQL." in findings[1].message


def test_a_newer_download_that_was_not_loaded_needs_attention():
    loaded = loaded_month()
    newer = Path("gcp-focus_2026-11_20261123T000000Z.csv")
    older = Path("gcp-focus_2026-11_20261101T000000Z.csv")

    [same] = bs.newest_download_findings(loaded, newer, "a" * 64, "load it")
    [not_loaded] = bs.newest_download_findings(loaded, newer, "b" * 64, "load it")
    [from_elsewhere] = bs.newest_download_findings(loaded, older, "b" * 64, "load it")

    assert same.level == bs.OK
    assert not_loaded.level == bs.ATTENTION and not_loaded.message.endswith("load it")
    assert from_elsewhere.level == bs.INFO


@pytest.mark.parametrize(
    "listing,level",
    [
        (bs.AwsExportListing(frozenset(), frozenset(), frozenset()), bs.INFO),
        (bs.AwsExportListing(frozenset({"2026-11"}), frozenset(), frozenset()), bs.ATTENTION),
        (
            bs.AwsExportListing(frozenset({"2026-11"}), frozenset({"2026-11"}), frozenset()),
            bs.ATTENTION,
        ),
        (
            bs.AwsExportListing(
                frozenset({"2026-11"}), frozenset({"2026-11"}), frozenset({"2026-11"})
            ),
            bs.OK,
        ),
    ],
)
def test_s3_findings_compare_the_export_with_the_last_download(listing, level):
    [finding] = bs.s3_export_findings("2026-11", listing)

    assert finding.level == level


def test_a_month_delivered_to_s3_but_not_loaded_needs_attention():
    listing = bs.AwsExportListing(
        frozenset({"2026-10", "2026-11"}), frozenset({"2026-11"}), frozenset({"2026-11"})
    )
    loaded = [loaded_month(provider="aws", billing_period="2026-11")]

    [status] = bs.months_only_in_s3(listing, loaded)

    assert (status.billing_period, status.status, status.needs_attention) == (
        "2026-10",
        bs.NOT_LOADED,
        True,
    )


# --- The whole check of one month, against files on disk -----------------------------------


def landed_csv(folder: Path, download_time: str, *rows: dict[str, str]) -> Path:
    path = folder / "gcp" / "2026-11" / f"gcp-focus_2026-11_{download_time}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(focus_csv_bytes(list(rows[0]), list(rows)))
    return path


def test_check_compares_postgresql_with_the_loaded_file_and_finds_a_newer_download(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    settings = Settings.from_env()
    loaded_file = landed_csv(tmp_path / "raw", "20261110T000000Z", cost_row("1.2"))
    loaded = loaded_month(
        loaded_file_name=loaded_file.name,
        loaded_file_sha256=hashlib.sha256(loaded_file.read_bytes()).hexdigest(),
        charges=bs.summarize_charges(bs.charge_rows_from_csv(loaded_file)),
    )
    now = datetime(2026, 11, 24, tzinfo=UTC)

    status = bs.check_loaded_month(loaded, settings, now, aws_export=None)

    assert status.status == bs.OPEN
    assert not status.needs_attention
    assert "Rows and BilledCost match" in " ".join(f.message for f in status.findings)

    landed_csv(tmp_path / "raw", "20261123T000000Z", cost_row("1.2"), cost_row("1.2"))
    status = bs.check_loaded_month(loaded, settings, now, aws_export=None)

    assert status.needs_attention
    assert any("has not been loaded" in f.message for f in status.findings)


# --- Reading PostgreSQL ---------------------------------------------------------------------


class FakeCursor:
    def __init__(self, rows: list[dict]):
        self.description = [type("Column", (), {"name": name}) for name in rows[0]]
        self._rows = [tuple(row.values()) for row in rows]

    def fetchall(self) -> list[tuple]:
        return self._rows


class FakeConnection:
    def __init__(self, snapshots: list[dict], charges: list[dict]):
        self.results = [FakeCursor(snapshots), FakeCursor(charges)]
        self.statements: list[str] = []

    def execute(self, statement: str):
        self.statements.append(statement)
        return None if statement.startswith("SET") else self.results.pop(0)


def test_loaded_months_are_read_read_only_and_grouped_by_snapshot():
    conn = FakeConnection(
        snapshots=[
            {
                "snapshot_id": "s1",
                "source_system": "aws-focus:bucket/export",
                "snapshot_key": "billing-month:2026-11",
                "source_filename": "aws-focus_2026-11_20261124T155047Z.csv",
                "source_sha256": "c" * 64,
                "record_count": 2,
                "ingested_at": datetime(2026, 11, 24, 16, tzinfo=UTC),
            }
        ],
        charges=[
            {
                "snapshot_id": "s1",
                "billing_currency": "USD",
                "billed_cost": Decimal(amount),
                "charge_period_start": datetime(2026, 11, 23, tzinfo=UTC),
                "charge_period_end": datetime(2026, 11, 24, 8, tzinfo=UTC),
                "billing_period_start": datetime(2026, 11, 1, tzinfo=UTC),
                "billing_period_end": NOVEMBER_END,
                "invoice_id": None,
            }
            for amount in ("0.037227", "-0.037227")
        ],
    )

    [month] = bs.read_loaded_months(conn)

    assert conn.statements[0] == "SET TRANSACTION READ ONLY"
    assert (month.provider, month.billing_period, month.charges.row_count) == ("aws", "2026-11", 2)
    assert month.charges.billed_cost_by_currency == {"USD": Decimal("0.000000")}


# --- The command ----------------------------------------------------------------------------


def run_check(monkeypatch, months: list[bs.LoadedMonth], *options: str):
    @contextmanager
    def no_database():
        yield object()

    monkeypatch.setattr(cli, "connection", no_database)
    monkeypatch.setattr(bs, "read_loaded_months", lambda conn: months)
    return CliRunner().invoke(cli.app, ["billing", "check", "--offline", *options])


def test_the_command_reports_each_month_and_exits_0_when_consistent(monkeypatch, tmp_path):
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))

    result = run_check(monkeypatch, [loaded_month()])

    assert result.exit_code == 0, result.output
    assert "Google Cloud | billing period 2026-11 |" in result.output
    assert "BilledCost: USD 1.00 (compare with the Google Cloud billing console)" in result.output
    assert "Checked 1 billing month(s); 0 need attention." in result.output


def test_the_command_exits_3_when_something_needs_attention(monkeypatch, tmp_path):
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))

    result = run_check(monkeypatch, [loaded_month(loaded_record_count=5)])

    assert result.exit_code == 3
    assert "Attention" in result.output


def test_the_command_filters_by_billing_period_and_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    months = [loaded_month(), loaded_month(billing_period="2026-10")]

    result = run_check(monkeypatch, months, "--billing-period", "2026-10", "--provider", "gcp")

    assert "billing period 2026-10" in result.output
    assert "billing period 2026-11" not in result.output
    assert run_check(monkeypatch, months, "--provider", "azure").exit_code == 2


def test_an_open_month_with_old_data_says_newer_charges_probably_exist():
    now = datetime(2026, 11, 24, tzinfo=UTC)

    [finding] = bs.data_age_findings(
        "gcp", "2026-11", bs.OPEN, datetime(2026, 11, 16, 6, tzinfo=UTC), now
    )

    assert finding.level == bs.INFO
    assert "7 days old" in finding.message
    assert "--dry-run" in finding.message
    assert (
        bs.data_age_findings("gcp", "2026-11", bs.OPEN, datetime(2026, 11, 23, tzinfo=UTC), now)
        == []
    )
    assert (
        bs.data_age_findings("aws", "2026-10", bs.INVOICED, datetime(2026, 11, 1, tzinfo=UTC), now)
        == []
    )


def test_s3_is_listed_only_when_aws_is_set_up(tmp_path):
    config = tmp_path / "config.toml"
    assert not bs.aws_export_is_configured(config)
    config.write_text('[gcp]\ntable = "t"\n', encoding="utf-8")
    assert not bs.aws_export_is_configured(config)
    config.write_text('[aws]\nbucket = "b"\n', encoding="utf-8")
    assert bs.aws_export_is_configured(config)
