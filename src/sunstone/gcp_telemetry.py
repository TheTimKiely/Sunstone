"""Read operational Cloud Monitoring data only on explicit request."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# Units remain in provider form: CPU utilization is a fraction, not percent.
METRIC_SPECS = {
    "aiplatform.googleapis.com/publisher/online_serving/model_invocation_count": (
        "AI",
        "Model invocations",
        "requests",
    ),
    "aiplatform.googleapis.com/publisher/online_serving/token_count": (
        "AI",
        "Model tokens",
        "tokens",
    ),
    "aiplatform.googleapis.com/publisher/online_serving/model_invocation_latencies": (
        "AI",
        "Model latency",
        "ms",
    ),
    "serviceruntime.googleapis.com/api/request_count": (
        "APIs",
        "Completed API requests",
        "requests",
    ),
    "compute.googleapis.com/instance/cpu/utilization": ("Compute", "CPU utilization", "fraction"),
    "compute.googleapis.com/instance/network/received_bytes_count": (
        "Compute",
        "Network bytes received",
        "bytes",
    ),
    "compute.googleapis.com/instance/network/sent_bytes_count": (
        "Compute",
        "Network bytes sent",
        "bytes",
    ),
    "storage.googleapis.com/storage/total_bytes": ("Storage", "Stored bytes", "bytes"),
    "storage.googleapis.com/api/request_count": ("Storage", "Storage API requests", "requests"),
    "pubsub.googleapis.com/topic/send_request_count": ("Pub/Sub", "Publish requests", "requests"),
    "bigquery.googleapis.com/query/scanned_bytes": ("BigQuery", "Query scanned bytes", "bytes"),
    "bigquery.googleapis.com/query/execution_count": ("BigQuery", "Query executions", "queries"),
}
METRICS = tuple(METRIC_SPECS)


def collect_monitoring(
    project: str,
    start: datetime,
    end: datetime,
    *,
    session: Any = None,
    max_pages: int = 10,
    now: datetime | None = None,
) -> dict:
    """Retain raw values/labels/distributions, without deriving financial cost.

    A bounded page count prevents an unexpectedly large telemetry download.
    Incomplete or inaccessible metrics are reported explicitly, never as zero.
    """
    end = min(end, now or datetime.now(UTC))
    result: dict[str, Any] = {
        "project": project,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "metrics": [],
        "errors": [],
        "source": "Cloud Monitoring API",
    }
    if start >= end:
        return {**result, "status": "WINDOW_NOT_STARTED"}
    if max_pages < 1:
        raise ValueError("max_pages must be positive")
    owned_session = session is None
    try:
        if session is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession

            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/monitoring.read"]
            )
            session = AuthorizedSession(credentials)
        for metric in METRICS:
            entry: dict[str, Any] = {
                "metric_type": metric,
                "service": METRIC_SPECS[metric][0],
                "display_name": METRIC_SPECS[metric][1],
                "unit": METRIC_SPECS[metric][2],
                "pages": [],
                "time_series": [],
            }
            result["metrics"].append(entry)
            params = {
                "filter": f'metric.type="{metric}" AND resource.labels.project_id="{project}"',
                "interval.startTime": start.isoformat(),
                "interval.endTime": end.isoformat(),
                "view": "FULL",
                "pageSize": 1000,
            }
            try:
                for _ in range(max_pages):
                    response = session.get(
                        f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries",
                        params=dict(params),
                        timeout=30,
                    )
                    if response.status_code != 200:
                        detail = (
                            response.json()
                            .get("error", {})
                            .get("message", "Monitoring request failed")
                        )
                        raise RuntimeError(f"HTTP {response.status_code}: {detail}")
                    payload = response.json()
                    entry["pages"].append(payload)
                    entry["time_series"].extend(payload.get("timeSeries", []))
                    if payload.get("executionErrors") or payload.get("unreachable"):
                        raise RuntimeError(
                            "Monitoring returned incomplete regions or execution errors; inspect saved pages"
                        )
                    token = payload.get("nextPageToken")
                    if not token:
                        entry["status"] = "FOUND" if entry["time_series"] else "EMPTY"
                        break
                    params["pageToken"] = token
                else:
                    entry["status"] = "TRUNCATED"
                    raise RuntimeError(
                        f"Telemetry page limit ({max_pages}) reached; results are incomplete"
                    )
                entry["series_count"] = len(entry["time_series"])
                entry["point_count"] = sum(
                    len(series.get("points", [])) for series in entry["time_series"]
                )
            except Exception as exc:  # noqa: BLE001 - recorded in the result, which ends PARTIAL or ERROR
                entry.setdefault("status", "ERROR")
                entry["error"] = str(exc)
                result["errors"].append(f"{metric}: {exc}")
        result["status"] = (
            "PARTIAL"
            if result["errors"]
            else "FOUND"
            if any(item["time_series"] for item in result["metrics"])
            else "EMPTY"
        )
    except Exception as exc:  # noqa: BLE001 - recorded in the result, which ends PARTIAL or ERROR
        result.update(status="ERROR")
        result["errors"].append(str(exc))
    finally:
        if owned_session and session is not None:
            session.close()
    return result
