from datetime import datetime, timezone
from types import SimpleNamespace

from sunstone.gcp_telemetry import METRICS, collect_monitoring

START = datetime(2026, 11, 1, tzinfo=timezone.utc)
END = datetime(2026, 12, 1, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 14, tzinfo=timezone.utc)


class Session:
    def __init__(self, respond):
        self.respond, self.calls = respond, []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.respond(url, kwargs)


def response(payload, code=200):
    return SimpleNamespace(status_code=code, json=lambda: payload)


def test_monitoring_paginates_and_preserves_labels_points_and_distributions():
    raw = {
        "metric": {"labels": {"type": "input", "model": "gemini"}},
        "valueType": "DISTRIBUTION",
        "points": [
            {
                "value": {
                    "distributionValue": {"count": "2", "mean": 12.5, "bucketCounts": ["1", "1"]}
                }
            }
        ],
    }

    def respond(url, options):
        if "pageToken" not in options["params"]:
            return response({"timeSeries": [raw], "nextPageToken": "page-2"})
        return response({"timeSeries": [raw]})

    session = Session(respond)
    result = collect_monitoring("project-test", START, END, session=session, now=NOW)
    assert result["status"] == "FOUND"
    assert len(session.calls) == len(METRICS) * 2
    assert result["metrics"][0]["time_series"] == [raw, raw]
    assert session.calls[0][1]["params"]["interval.endTime"] == NOW.isoformat()
    assert session.calls[0][1]["params"]["view"] == "FULL"
    assert 'project_id="project-test"' in session.calls[0][1]["params"]["filter"]
    assert session.calls[1][1]["params"]["pageToken"] == "page-2"


def test_permission_failure_is_an_error_not_empty_telemetry():
    session = Session(
        lambda *args: response(
            {"error": {"message": "Monitoring Viewer permission required"}}, 403
        )
    )
    result = collect_monitoring("project-test", START, END, session=session, now=NOW)
    assert result["status"] == "PARTIAL"
    assert all(metric["status"] == "ERROR" for metric in result["metrics"])
    assert "permission required" in result["errors"][0]


def test_page_limit_marks_incomplete_results():
    session = Session(
        lambda *args: response({"timeSeries": [{"points": []}], "nextPageToken": "more"})
    )
    result = collect_monitoring("project-test", START, END, session=session, now=NOW, max_pages=1)
    assert result["status"] == "PARTIAL"
    assert all(metric["status"] == "TRUNCATED" for metric in result["metrics"])


def test_empty_metrics_are_distinct_from_failures():
    result = collect_monitoring(
        "project-test", START, END, session=Session(lambda *args: response({})), now=NOW
    )
    assert result["status"] == "EMPTY"
    assert result["errors"] == []


def test_future_window_never_calls_monitoring():
    def forbidden(*args):
        raise AssertionError("Future intervals must not query Monitoring")

    session = Session(forbidden)
    result = collect_monitoring("project-test", END, END, session=session, now=NOW)
    assert result["status"] == "WINDOW_NOT_STARTED"
    assert session.calls == []


def test_partial_regions_keep_raw_pages_and_report_failure():
    session = Session(lambda *args: response({"timeSeries": [], "unreachable": ["region-1"]}))
    result = collect_monitoring("project-test", START, END, session=session, now=NOW)
    assert result["status"] == "PARTIAL"
    assert result["metrics"][0]["pages"][0]["unreachable"] == ["region-1"]


def test_collection_covers_non_ai_services_with_explicit_units():
    result = collect_monitoring(
        "project-test", START, END, session=Session(lambda *args: response({})), now=NOW
    )
    assert {entry["service"] for entry in result["metrics"]} == {
        "AI",
        "APIs",
        "Compute",
        "Storage",
        "Pub/Sub",
        "BigQuery",
    }
    assert all(entry["unit"] and entry["status"] == "EMPTY" for entry in result["metrics"])
