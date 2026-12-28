"""Local time in the dashboard and the MCP servers: the same moments, shown in another zone,
while charge days and amounts stay as billed. Expected times are worked out by hand: New York
is UTC-5 in December and UTC-4 in July."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sunstone_fixture_data import COST_LOADED_AT, small_sunstone_data

from sunstone import local_time
from sunstone.adapters.mcp_http_server import serve_http_settings
from sunstone.mcp_server import server_instructions, with_local_times
from sunstone.services import spend
from sunstone.services.data_trust import check_data_freshness
from sunstone.services.fixed_answers import freshness_text

NEW_YORK = "America/New_York"
DASHBOARD_DIR = Path(__file__).parents[1] / "src" / "workloads" / "metrics_dashboard"


def freeze_now(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(local_time, "datetime", FrozenDatetime)


@pytest.fixture
def in_new_york(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, NEW_YORK)


def test_a_moment_is_shown_in_local_time_with_daylight_saving(in_new_york):
    assert (
        local_time.local_text(datetime(2026, 12, 7, 1, 39, tzinfo=UTC)) == "2026-12-06 20:39 EST"
    )
    assert local_time.local_text(datetime(2026, 7, 7, 1, 39, tzinfo=UTC)) == "2026-07-06 21:39 EDT"


def test_a_zone_without_a_short_name_is_shown_as_its_offset(monkeypatch):
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, "America/Sao_Paulo")
    assert (
        local_time.local_text(datetime(2026, 12, 7, 1, 39, tzinfo=UTC))
        == "2026-12-06 22:39 UTC-03:00"
    )


def test_the_setting_wins_over_the_callers_zone_which_wins_over_the_computers(monkeypatch):
    moment = datetime(2026, 12, 7, 1, 39, tzinfo=UTC)
    london = ZoneInfo("Europe/London")
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, NEW_YORK)
    assert local_time.local_text(moment, london) == "2026-12-06 20:39 EST"
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, " ")
    assert local_time.local_text(moment, london) == "2026-12-07 01:39 GMT"
    assert local_time.to_local(moment).utcoffset() == moment.astimezone().utcoffset()


@pytest.mark.parametrize("name", ["New York", "America", "../etc/passwd"])
def test_a_name_that_is_not_a_zone_stops_the_server_before_it_serves(monkeypatch, name):
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, name)
    with pytest.raises(ValueError, match="SUNSTONE_TIME_ZONE is .* not a time zone"):
        serve_http_settings()


def test_a_time_without_a_zone_is_refused_rather_than_guessed():
    with pytest.raises(ValueError, match="no time zone"):
        local_time.to_local(datetime(2026, 12, 7))


def test_mcp_answers_give_load_times_in_local_time(in_new_york):
    result = check_data_freshness(data=small_sunstone_data())

    sent = result.model_dump(mode="json")
    assert sent["as_of"] == "2026-12-06T20:39:00-05:00"
    cost = next(row for row in sent["answer"]["rows"] if row["kind"] == "cost")
    assert cost["last_loaded_at"] == "2026-12-06T20:39:00-05:00"
    assert result.as_of == COST_LOADED_AT  # the same moment
    assert "data as of 2026-12-06 20:39 EST" in result.source
    text = freshness_text(result)
    assert "2026-12-06 20:39 EST" in text
    assert "UTC" not in text


def test_the_zone_changes_no_amount_period_or_result_id(monkeypatch):
    data = small_sunstone_data()
    today = date(2026, 12, 14)
    results = []
    for zone in ("UTC", NEW_YORK, "Asia/Tokyo"):
        monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, zone)
        results.append(
            spend.get_spend_trend("2026-11", "day", "BilledCost", data=data, today=today)
        )

    first = results[0]
    assert first.answer.total is not None
    for other in results[1:]:
        assert other.answer == first.answer
        assert other.period == first.period
        assert other.result_id == first.result_id


def test_last_month_is_counted_from_the_local_date(monkeypatch):
    # 02:00 UTC on 1 December is still 30 November in New York.
    freeze_now(monkeypatch, datetime(2026, 12, 1, 2, tzinfo=UTC))
    data = small_sunstone_data()

    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, NEW_YORK)
    assert spend.summarize_spend("last month", data=data).period.label == "October 2026"
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, "UTC")
    assert spend.summarize_spend("last month", data=data).period.label == "November 2026"


def test_the_stdio_servers_provenance_times_are_local(in_new_york):
    row = {"loaded_at": COST_LOADED_AT, "file_made_at": None, "row_count": 2}
    assert with_local_times(row) == {
        "loaded_at": "2026-12-06T20:39:00-05:00",
        "file_made_at": None,
        "row_count": 2,
    }
    instructions = server_instructions()
    assert "Charge days and billing months are UTC" in instructions
    assert " EST." in instructions or " EDT." in instructions


def test_the_dashboard_uses_the_viewers_browser_zone_unless_one_is_set(monkeypatch):
    monkeypatch.syspath_prepend(str(DASHBOARD_DIR))
    import viewer_time

    monkeypatch.delenv(local_time.TIME_ZONE_VARIABLE)
    monkeypatch.setattr(viewer_time.st, "context", SimpleNamespace(timezone=NEW_YORK))
    loads = pd.DataFrame(
        {
            "domain": ["cost", "labor"],
            "last_loaded_at": pd.to_datetime([COST_LOADED_AT, None], utc=True),
        }
    )

    shown = viewer_time.with_viewer_times(loads)

    assert shown["last_loaded_at"].iloc[0] == "2026-12-06 20:39 EST"
    assert pd.isna(shown["last_loaded_at"].iloc[1])
    assert viewer_time.viewer_date(COST_LOADED_AT) == date(2026, 12, 6)
    monkeypatch.setenv(local_time.TIME_ZONE_VARIABLE, "Asia/Tokyo")
    assert viewer_time.viewer_text(COST_LOADED_AT) == "2026-12-07 10:39 JST"
    sys.modules.pop("viewer_time", None)
