"""Read recorded workload evidence without executing or replaying a workload.

Cloud helpers are opt-in reads for dashboard buttons. Discovery and metrics never
create Google clients or infer missing observations.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit


REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RUNS_ROOT = REPO_ROOT / "data/local/gcp-workloads"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class RunSnapshot:
    directory: Path
    manifest: dict[str, Any]
    error: str | None = None

    @property
    def run_id(self) -> str:
        value = self.manifest.get("run_id")
        return value if isinstance(value, str) and value else self.directory.name

    @property
    def status(self) -> str:
        if self.error:
            return "unreadable"
        value = self.manifest.get("status")
        return value if isinstance(value, str) and value else "unknown"


def run_label(run: RunSnapshot) -> str:
    """Compact presentation only; navigation still uses the complete directory ID."""
    symbol = {"complete": "✓", "failed": "✗", "running": "…"}.get(run.status, "?")
    try:
        started = datetime.fromisoformat(
            str(run.manifest.get("started_at")).replace("Z", "+00:00")
        )
        if started.tzinfo is None:
            raise ValueError("Timestamp has no timezone")
        label_time = started.astimezone(timezone.utc).strftime("%d %b %H:%M")
    except (ValueError, TypeError, OverflowError):
        label_time = "Unknown time"
    # Typographic spaces remain visible in Markdown radio labels, unlike repeated ASCII spaces.
    return f"{symbol}\u2002\u2002{label_time}\u2003·\u2003{run.run_id[-4:]}"


def read_artifact(directory: Path, relative_path: str, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    """Read a bounded artifact whose resolved path stays inside its run directory."""
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("Artifact path is missing")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1:
        raise ValueError("Artifact byte limit must be a positive integer")
    # Recognize both path separator styles even when tests run on another OS.
    if re.match(r"^[A-Za-z]:", relative_path) or relative_path.startswith(("/", "\\")):
        raise ValueError("Artifact path must be relative to its run")
    normalized = relative_path.replace("\\", "/")
    if ".." in normalized.split("/"):
        raise ValueError("Artifact path cannot traverse outside its run")
    root = Path(directory).resolve()
    candidate = (root / normalized).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError("Artifact path resolves outside its run")
    with candidate.open("rb") as handle:
        content = handle.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError(f"Artifact exceeds the {max_bytes:,}-byte preview limit")
    return content


def load_run(directory: Path) -> RunSnapshot:
    directory = Path(directory)
    try:
        value = json.loads(
            read_artifact(directory, "manifest.json", MAX_MANIFEST_BYTES).decode("utf-8-sig")
        )
        if not isinstance(value, dict):
            raise ValueError("Run manifest must contain a JSON object")
        if "requests" in value and not isinstance(value["requests"], list):
            raise ValueError("Run requests must contain a JSON list")
        return RunSnapshot(directory, value)
    except (OSError, ValueError, UnicodeError) as exc:
        return RunSnapshot(directory, {}, f"Could not read manifest: {exc}")


def discover_runs(root: Path = DEFAULT_RUNS_ROOT) -> list[RunSnapshot]:
    """Find actual run directories, including malformed manifests for inspection."""
    root = Path(root)
    if not root.is_dir():
        return []
    try:
        directories = [
            entry
            for entry in root.iterdir()
            if entry.is_dir() and not entry.is_symlink() and (entry / "manifest.json").is_file()
        ]
    except OSError:
        return []
    # Workload directory names start with a UTC timestamp. Prefer valid recorded
    # start times, and retain deterministic ordering for incomplete manifests.
    runs = [load_run(directory) for directory in directories]
    return sorted(
        runs,
        key=lambda run: (
            str(run.manifest.get("started_at") or run.directory.name),
            run.directory.name,
        ),
        reverse=True,
    )


def _number(value: Any) -> int | float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    ):
        return value
    return None


def _sum_known(values: list[Any]) -> int | float | None:
    observed = [number for value in values if (number := _number(value)) is not None]
    return sum(observed) if observed else None


def _records(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _elapsed(start: Any, end: Any) -> float | None:
    try:
        left = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        right = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
        if left.tzinfo is None or right.tzinfo is None:
            return None
        seconds = (right - left).total_seconds()
        return seconds if seconds >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _inference_failed(event: dict[str, Any]) -> bool:
    """A not-yet-successful call is not a failure until failure is recorded."""
    if event.get("successful") is not False:
        return False
    model_stages = [
        stage for stage in _records(event.get("stages")) if stage.get("name") == "gemini"
    ]
    if model_stages:
        return model_stages[-1].get("status") == "failed"
    # Legacy runs lack spans. A recorded error or completion disambiguates their
    # initial successful=False flag from a request that is still in progress.
    return any(
        event.get(field) is not None
        for field in (
            "error_code",
            "error",
            "inference_completed_at",
            "completed_at",
        )
    )


def metrics(manifest: dict[str, Any]) -> dict[str, Any]:
    """Summarize recorded values; missing values stay unknown rather than zero."""
    requests = _records(manifest.get("requests"))
    attempted = [
        item
        for item in requests
        if item.get("inference_attempted") is True
        or (
            "inference_attempted" not in item
            and (
                item.get("successful") is True
                or any(
                    item.get(field) is not None
                    for field in ("latency_ms", "response_id", "provider_usage", "completed_at")
                )
            )
        )
    ]
    latencies = [_number(item.get("latency_ms")) for item in attempted]
    known_latencies = [value for value in latencies if value is not None]
    objects = _records(manifest.get("storage_objects"))
    result = {
        "run_status": manifest.get("status", "unknown"),
        "task_count": len(requests),
        "inference_attempts": len(attempted),
        "successful_calls": sum(item.get("successful") is True for item in attempted),
        "failed_calls": sum(_inference_failed(item) for item in attempted),
        "pending_tasks": len(requests) - len(attempted),
        "avg_latency_ms": sum(known_latencies) / len(known_latencies) if known_latencies else None,
        "latency_known": len(known_latencies),
        "latency_unknown": len(attempted) - len(known_latencies),
        "uploaded_bytes": _sum_known([item.get("bytes") for item in objects]),
        "downloaded_bytes": _sum_known([item.get("downloaded_bytes") for item in objects]),
        "elapsed_seconds": _elapsed(manifest.get("started_at"), manifest.get("finished_at")),
    }
    for field in ("input_tokens", "output_tokens"):
        values = [item.get(field) for item in attempted]
        known = sum(_number(value) is not None for value in values)
        result.update(
            {
                field: _sum_known(values),
                field + "_known": known,
                field + "_unknown": len(values) - known,
            }
        )
    return result


def _project(manifest: dict) -> str | None:
    value = manifest.get("project")
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{4,61}[a-z0-9]", value)
        else None
    )


def _table_parts(value: Any) -> tuple[str, str, str] | None:
    if not isinstance(value, str):
        return None
    parts = value.split(".")
    if len(parts) != 3 or not _project({"project": parts[0]}):
        return None
    if not all(re.fullmatch(r"[A-Za-z0-9_]{1,1024}", part) for part in parts[1:]):
        return None
    return tuple(parts)


def console_links(manifest: dict[str, Any], event: dict[str, Any] | None = None) -> dict[str, str]:
    """Generate navigational console links without contacting Google Cloud."""
    project = _project(manifest)
    if not project:
        return {}
    query = {"project": project}
    links = {
        "Project": "https://console.cloud.google.com/home/dashboard?" + urlencode(query),
        "Logs": "https://console.cloud.google.com/logs/query?" + urlencode(query),
        "Vertex AI": "https://console.cloud.google.com/vertex-ai?" + urlencode(query),
    }
    if parts := _table_parts(manifest.get("bigquery_table")):
        links["BigQuery table"] = "https://console.cloud.google.com/bigquery?" + urlencode(
            {
                "project": project,
                "p": parts[0],
                "d": parts[1],
                "t": parts[2],
                "page": "table",
            }
        )
    for index, job in enumerate(_records(manifest.get("bigquery_jobs"))):
        if not isinstance(job, dict) or not isinstance(job.get("job_id"), str):
            continue
        location = manifest.get("bigquery_location")
        if (
            isinstance(location, str)
            and re.fullmatch(r"[A-Za-z0-9_-]+", location)
            and re.fullmatch(r"[A-Za-z0-9_-]+", job["job_id"])
        ):
            name = f"BigQuery {job.get('kind', 'job')} {index + 1}"
            links[name] = "https://console.cloud.google.com/bigquery?" + urlencode(
                {
                    "project": project,
                    "j": f"bq:{location}:{job['job_id']}",
                    "page": "queryresults",
                }
            )
    if event:
        value = event.get("input_object", {})
        uri = value.get("uri") if isinstance(value, dict) else None
        if isinstance(uri, str) and uri.startswith("gs://"):
            parsed = urlsplit(uri)
            if parsed.netloc and parsed.path.strip("/"):
                links["Input object"] = (
                    "https://console.cloud.google.com/storage/browser/_details/"
                    + quote(parsed.netloc, safe="")
                    + "/"
                    + quote(parsed.path.lstrip("/"), safe="/")
                    + "?"
                    + urlencode(query)
                )
    return links


def fetch_gcs_object(
    uri: str, generation: str | int | None = None, max_bytes: int = 1024 * 1024
) -> dict:
    """Explicit bounded read of an existing object; never called during refresh."""
    if not isinstance(uri, str) or not uri.startswith("gs://"):
        raise ValueError("Expected a gs://bucket/object URI")
    parsed = urlsplit(uri)
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]", parsed.netloc)
        or not parsed.path.lstrip("/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Expected a gs://bucket/object URI without query or fragment")
    if (
        not isinstance(max_bytes, int)
        or isinstance(max_bytes, bool)
        or not 1 <= max_bytes <= 2 * 1024 * 1024
    ):
        raise ValueError("Cloud object preview limit must be between 1 byte and 2 MiB")
    if generation is not None and not re.fullmatch(r"[0-9]+", str(generation)):
        raise ValueError("Object generation must be numeric")
    from google.cloud import storage

    with storage.Client() as client:
        blob = client.bucket(parsed.netloc).blob(
            parsed.path.lstrip("/"), generation=int(generation) if generation is not None else None
        )
        # A range read caps network transfer even if an unexpected object is huge.
        content = blob.download_as_bytes(start=0, end=max_bytes, timeout=30, retry=None)
        if len(content) > max_bytes:
            raise ValueError(f"Cloud object exceeds the {max_bytes:,}-byte preview limit")
        return {
            "uri": uri,
            "text": content.decode("utf-8-sig"),
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "generation": str(blob.generation) if blob.generation is not None else None,
        }


def fetch_bigquery_rows(
    manifest: dict[str, Any], maximum_bytes_billed: int = 10 * 1024 * 1024, limit: int = 100
) -> dict:
    """Explicit read-only query of one recorded run, with bounded scan and results."""
    parts = _table_parts(manifest.get("bigquery_table"))
    project = _project(manifest)
    run_id = manifest.get("run_id")
    location = manifest.get("bigquery_location")
    if not project or not parts or parts[0] != project:
        raise ValueError(
            "A valid recorded project and matching fully qualified BigQuery table are required"
        )
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        raise ValueError("A valid recorded run ID is required")
    if not isinstance(location, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", location):
        raise ValueError("A valid recorded BigQuery location is required")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("BigQuery row preview limit must be between 1 and 100")
    if (
        not isinstance(maximum_bytes_billed, int)
        or isinstance(maximum_bytes_billed, bool)
        or not 10 * 1024 * 1024 <= maximum_bytes_billed <= 1024 * 1024 * 1024
    ):
        raise ValueError("BigQuery scan limit must be between 10 MiB and 1 GiB")
    try:
        started = datetime.fromisoformat(str(manifest.get("started_at")).replace("Z", "+00:00"))
        if started.tzinfo is None:
            raise ValueError("Run start time must include its UTC offset")
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "A valid recorded run start time is required for partition pruning"
        ) from exc
    from google.cloud import bigquery

    with bigquery.Client(project=project) as client:
        job = client.query(
            f"SELECT * FROM `{'.'.join(parts)}` WHERE run_id = @run_id AND occurred_at >= @run_start "
            "ORDER BY occurred_at, usage_id LIMIT @row_limit",
            location=location,
            timeout=30,
            job_retry=None,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("run_id", "STRING", run_id),
                    bigquery.ScalarQueryParameter("run_start", "TIMESTAMP", started),
                    bigquery.ScalarQueryParameter("row_limit", "INT64", limit),
                ],
                maximum_bytes_billed=maximum_bytes_billed,
                use_query_cache=True,
            ),
        )
        rows = [
            dict(row.items()) for row in job.result(timeout=30, max_results=limit, job_retry=None)
        ]
        return {
            "rows": rows,
            "job_id": job.job_id,
            "location": location,
            "total_bytes_processed": job.total_bytes_processed,
            "total_bytes_billed": job.total_bytes_billed,
            "cache_hit": job.cache_hit,
        }
