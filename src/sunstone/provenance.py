"""Provenance: where each piece of data came from, when, and what was done to it.

Every time Sunstone retrieves data (an API request, a file download) or
changes it (loading, transforming, calculating), it records one provenance
event. Together the events answer, for any number on the dashboard: where did
this data come from, when was it retrieved, and what was done to it?

Events are appended to a JSON Lines file (one JSON object per line), by
default data/provenance/events.jsonl. The file is append-only: events are
never edited or removed, so it is a complete history. Loading the events into
PostgreSQL comes later.

All events from one program run share a run ID, so a run can be traced end
to end. An event's ``inputs`` lists the events or tables it was produced
from; following those links backwards is called data lineage.

All provenance code lives in this module. Other code calls it rather than
writing provenance records itself.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The kinds of step that produce an event, as listed in CLAUDE.md.
EVENT_TYPES = ("api_request", "file_download", "file_load", "transformation", "calculation")
PROVIDERS = ("aws", "gcp")
STATUSES = ("success", "failure")
BILLING_PERIOD_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")  # a billing month, YYYY-MM


@dataclass(frozen=True)
class ProvenanceEvent:
    """One step that retrieved or changed data. Field order matches CLAUDE.md."""

    event_id: str  # unique ID for this event
    run_id: str  # shared by all events in one program run
    event_time_utc: str  # when the event was recorded, ISO 8601 in UTC
    event_type: str  # one of EVENT_TYPES
    provider: str  # one of PROVIDERS
    source: str  # where the data came from: API operation, s3:// URI, BigQuery table, or file path
    request_parameters: dict[
        str, Any
    ]  # parameters used, such as the billing period; never secrets
    destination: str | None  # where the data went: file path or PostgreSQL table
    row_count: int | None  # rows produced, where applicable
    size_bytes: int | None  # file size, where applicable
    sha256: str | None  # checksum of the file downloaded or written
    focus_version: str | None  # FOCUS version of the data, if known
    billing_period: str | None  # the billing month the data covers, YYYY-MM
    duration_seconds: float | None  # how long the step took
    status: str  # one of STATUSES
    error_message: str | None  # the error, when status is "failure"
    inputs: tuple[str, ...]  # event IDs or tables this step used: the data lineage


@dataclass(frozen=True)
class ProvenanceRun:
    """One program run: its run ID and the events file its events are appended to.

    Start one per command with ProvenanceRun.start(), then pass it to every
    step that records an event, so all of the run's events share its run ID.
    """

    run_id: str
    events_path: Path

    @classmethod
    def start(cls, events_path: Path) -> ProvenanceRun:
        # A readable run ID that sorts by start time, such as 20261117T180529Z-1a2b3c4d.
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        logger.info(
            "Started provenance run %s; its events will be appended to %s.", run_id, events_path
        )
        return cls(run_id=run_id, events_path=events_path)

    def record_event(
        self,
        *,
        event_type: str,
        provider: str,
        source: str,
        status: str,
        request_parameters: dict[str, Any] | None = None,
        destination: str | None = None,
        row_count: int | None = None,
        size_bytes: int | None = None,
        sha256: str | None = None,
        focus_version: str | None = None,
        billing_period: str | None = None,
        duration_seconds: float | None = None,
        error_message: str | None = None,
        inputs: Sequence[str] = (),
    ) -> ProvenanceEvent:
        """Append one event to the events file and return it.

        Raises ValueError for an unknown event type, provider or status, a
        malformed billing period, or a failure without an error message.
        """
        _check_choice("event_type", event_type, EVENT_TYPES)
        _check_choice("provider", provider, PROVIDERS)
        _check_choice("status", status, STATUSES)
        if billing_period is not None and not BILLING_PERIOD_PATTERN.fullmatch(billing_period):
            raise ValueError(f"billing_period must be a month as YYYY-MM, not {billing_period!r}")
        if status == "failure" and not error_message:
            raise ValueError("A failure event needs an error_message saying what went wrong")
        if status == "success" and error_message:
            raise ValueError("A success event must not have an error_message")

        event = ProvenanceEvent(
            event_id=str(uuid.uuid4()),
            run_id=self.run_id,
            event_time_utc=datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            event_type=event_type,
            provider=provider,
            source=source,
            request_parameters=dict(request_parameters or {}),
            destination=destination,
            row_count=row_count,
            size_bytes=size_bytes,
            sha256=sha256,
            focus_version=focus_version,
            billing_period=billing_period,
            duration_seconds=round(duration_seconds, 3) if duration_seconds is not None else None,
            status=status,
            error_message=error_message,
            inputs=tuple(inputs),
        )
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        # Mode "a" only ever adds to the end of the file; earlier events are never rewritten.
        with self.events_path.open("a", encoding="utf-8") as events_file:
            events_file.write(json.dumps(asdict(event), ensure_ascii=False) + "\n")
        logger.debug(
            "Recorded provenance event %s: %s %s from %s to %s (%s).",
            event.event_id,
            provider,
            event_type,
            source,
            destination,
            status,
        )
        return event


def read_provenance_events(events_path: Path) -> list[ProvenanceEvent]:
    """Read every event from an events file, oldest first."""
    events = []
    with events_path.open(encoding="utf-8") as events_file:
        for line in events_file:
            fields = json.loads(line)
            fields["inputs"] = tuple(fields["inputs"])
            events.append(ProvenanceEvent(**fields))
    return events


def _check_choice(field_name: str, value: str, allowed_values: tuple[str, ...]) -> None:
    if value not in allowed_values:
        raise ValueError(f"{field_name} must be one of {', '.join(allowed_values)}; got {value!r}")
