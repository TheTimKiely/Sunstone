"""Provenance: where each piece of data came from, when, and what was done to it.

Every time Sunstone retrieves data (an API request, a file download) or
changes it (loading, transforming, calculating), it records one provenance
event. Together the events answer, for any number on the dashboard: where did
this data come from, when was it retrieved, and what was done to it?

Events are appended to a JSON Lines file (one JSON object per line), by
default data/provenance/events.jsonl. The file is append-only: events are
never edited or removed, so it is a complete history. Loading the events into
PostgreSQL comes later. A file_load event's sha256 equals the loaded batch's
sunstone.ingestion_batch.source_sha256, which links the two.

All events from one program run share a run ID, so a run can be traced end
to end. An event's ``inputs`` lists the events or tables it was produced
from; following those links backwards is called data lineage.

All provenance code lives in this module. Other code calls it rather than
writing provenance records itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The kinds of step that produce an event, as listed in CLAUDE.md, plus file_generation:
# a file Sunstone wrote itself (the synthetic company), recorded like a download so a load of
# it can be traced back to how it was made.
EVENT_TYPES = (
    "api_request",
    "file_download",
    "file_generation",
    "file_load",
    "transformation",
    "calculation",
)
# Where data comes from: a cloud or AI provider, "ollama" for a model on your own Ollama server,
# or "sunstone" for data Sunstone generated.
PROVIDERS = ("aws", "gcp", "anthropic", "openai", "ollama", "sunstone")
STATUSES = ("success", "failure")
BILLING_PERIOD_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")  # a billing month, YYYY-MM
# The SourceSystem in every event of a contract extraction evaluation. The queries that trace a
# company's figures leave these events out: they are about how well a model reads contracts, and
# no spend or value figure comes from them.
EVALUATION_SOURCE_SYSTEM = "sunstone-eval:contract_extraction"
# The SourceSystem in every event of a company's own contracts (stored_contracts.py).
CONTRACT_SOURCE_SYSTEM = "sunstone-contract"
NOT_AN_EVALUATION_EVENT_SQL = (
    f"request_parameters ->> 'SourceSystem' IS DISTINCT FROM '{EVALUATION_SOURCE_SYSTEM}'"
)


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


def new_run_id() -> str:
    """A readable run ID that sorts by start time, such as 20261117T180529Z-1a2b3c4d."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]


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
        run_id = new_run_id()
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
            event_time_utc=datetime.now(UTC)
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


# Which provider a loaded file belongs to, from the start of the source_system name that a
# load records: `sunstone billing load` (see ingest_source_system in billing/aws_focus.py and
# billing/gcp_focus.py) and `sunstone usage download aws` (usage/aws_bedrock_metrics.py).
# Other source names are generic FOCUS loads with no Sunstone provider.
PROVIDER_BY_SOURCE_SYSTEM_PREFIX = {
    "aws-focus:": "aws",
    "gcp-focus:": "gcp",
    "aws-cloudwatch:": "aws",
    # `sunstone billing download anthropic|openai` (billing/anthropic_costs.py, openai_costs.py)
    "anthropic-": "anthropic",
    "openai-": "openai",
    "sunstone-example:": "sunstone",  # `sunstone example load` (example_company.py)
    EVALUATION_SOURCE_SYSTEM: "sunstone",  # contract_evaluation/stored_runs.py
    CONTRACT_SOURCE_SYSTEM: "sunstone",  # stored_contracts.py
}
# The events that can have written a file the loader reads: a download, a transformation, or
# a generation by Sunstone itself.
FILE_WRITING_EVENT_TYPES = ("file_download", "transformation", "file_generation")


def record_file_generation(
    provenance_run: ProvenanceRun,
    *,
    generator: str,
    file_path: Path,
    row_count: int,
    generation_parameters: dict[str, Any],
    duration_seconds: float,
    inputs: Sequence[str] = (),
) -> ProvenanceEvent:
    """Record one file_generation event: a file Sunstone wrote itself, such as the company data.

    The event plays the part a file_download plays for provider data: a later file_load of the
    same file (same path and SHA-256) lists this event as its input. generation_parameters
    says how the file was made, for example the generator's version and the random seed. inputs
    are the events the file's contents came from, if any.
    """
    file_bytes = file_path.read_bytes()
    return provenance_run.record_event(
        event_type="file_generation",
        provider="sunstone",
        source=generator,
        destination=str(file_path),
        status="success",
        request_parameters=generation_parameters,
        row_count=row_count,
        size_bytes=len(file_bytes),
        sha256=hashlib.sha256(file_bytes).hexdigest(),
        duration_seconds=duration_seconds,
        inputs=inputs,
    )


def record_file_load(
    provenance_run: ProvenanceRun,
    *,
    source_path: Path,
    destination_table: str,
    source_system: str,
    snapshot_key: str,
    dataset: str,
    focus_version: str | None,  # None for data that is not FOCUS, such as usage metrics
    billing_period: str | None,
    row_count: int | None,
    duration_seconds: float,
    error: BaseException | None = None,
) -> ProvenanceEvent | None:
    """Record one file_load event: a FOCUS file loaded into a PostgreSQL table.

    A file load is the step that copies a downloaded or prepared file into the database. The
    event's inputs are the earlier events that wrote this exact file (same path and SHA-256),
    which links the database rows back to the provider request. Pass error when the load
    failed; the event is then a failure with that error's message.

    Returns None, and logs a warning, when source_system belongs to no known provider, because
    an event's provider must be one of PROVIDERS.
    """
    provider = next(
        (
            provider
            for prefix, provider in PROVIDER_BY_SOURCE_SYSTEM_PREFIX.items()
            if source_system.startswith(prefix)
        ),
        None,
    )
    if provider is None:
        logger.warning(
            "No provenance event recorded for loading %s into %s: source system %r is not an "
            "AWS or Google Cloud FOCUS export, so it has no provider.",
            source_path,
            destination_table,
            source_system,
        )
        return None

    file_bytes = source_path.read_bytes() if source_path.is_file() else None
    sha256 = hashlib.sha256(file_bytes).hexdigest() if file_bytes is not None else None
    inputs = (
        find_events_that_wrote(provenance_run.events_path, source_path, sha256) if sha256 else ()
    )
    if not inputs:
        logger.warning(
            "No earlier provenance event wrote %s with this SHA-256, so its lineage starts at "
            "this load.",
            source_path,
        )
    return provenance_run.record_event(
        event_type="file_load",
        provider=provider,
        source=str(source_path),
        destination=destination_table,
        status="failure" if error else "success",
        request_parameters={
            "SourceSystem": source_system,
            "SnapshotKey": snapshot_key,
            "Dataset": dataset,
        },
        row_count=row_count,
        size_bytes=len(file_bytes) if file_bytes is not None else None,
        sha256=sha256,
        focus_version=focus_version,
        billing_period=billing_period,
        duration_seconds=duration_seconds,
        error_message=f"{type(error).__name__}: {error}" if error else None,
        inputs=inputs,
    )


def find_events_that_wrote(events_path: Path, file_path: Path, sha256: str) -> tuple[str, ...]:
    """The IDs of successful download or transformation events that wrote this exact file.

    A match needs the same file path and the same SHA-256, so a file changed after it was
    written is not linked to the event that wrote the earlier version.
    """
    if not events_path.is_file():
        return ()
    resolved_file_path = file_path.resolve()
    return tuple(
        event.event_id
        for event in read_provenance_events(events_path)
        if event.event_type in FILE_WRITING_EVENT_TYPES
        and event.status == "success"
        and event.sha256 == sha256
        and event.destination is not None
        and Path(event.destination).resolve() == resolved_file_path
    )


def read_provenance_events(events_path: Path) -> list[ProvenanceEvent]:
    """Read every event from an events file, oldest first."""
    events = []
    with events_path.open(encoding="utf-8") as events_file:
        for line in events_file:
            fields = json.loads(line)
            fields["inputs"] = tuple(fields["inputs"])
            events.append(ProvenanceEvent(**fields))
    return events


INSERT_PROVENANCE_EVENT_SQL = """
INSERT INTO sunstone.provenance_events (
    event_id, run_id, event_time_utc, event_type, provider, source, request_parameters,
    destination, row_count, size_bytes, sha256, focus_version, billing_period,
    duration_seconds, status, error_message, inputs
) VALUES (
    %(event_id)s, %(run_id)s, %(event_time_utc)s, %(event_type)s, %(provider)s, %(source)s,
    %(request_parameters)s, %(destination)s, %(row_count)s, %(size_bytes)s, %(sha256)s,
    %(focus_version)s, %(billing_period)s, %(duration_seconds)s, %(status)s,
    %(error_message)s, %(inputs)s
)
ON CONFLICT (event_id) DO NOTHING
"""


def load_provenance_events(conn: Any, events_path: Path) -> tuple[int, int]:
    """Copy the events file into sunstone.provenance_events, so the dashboard can trace figures.

    The events file is append-only and every event has its own ID, so loading again adds only
    the events not loaded before: loading is repeatable. Returns (events in the file, events
    newly added). Commits on success and rolls back on any failure.
    """
    events = read_provenance_events(events_path)
    added = 0
    try:
        for event in events:
            fields = asdict(event)
            fields["request_parameters"] = json.dumps(fields["request_parameters"])
            fields["inputs"] = list(fields["inputs"])
            added += conn.execute(INSERT_PROVENANCE_EVENT_SQL, fields).rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info(
        "Loaded provenance events from %s to PostgreSQL table sunstone.provenance_events "
        "(%d events in the file, %d new).",
        events_path,
        len(events),
        added,
    )
    return len(events), added


def _check_choice(field_name: str, value: str, allowed_values: tuple[str, ...]) -> None:
    if value not in allowed_values:
        raise ValueError(f"{field_name} must be one of {', '.join(allowed_values)}; got {value!r}")


PROVENANCE_TRAIL_SQL = f"""
-- For each file most recently loaded into each table: the load, the step that made the file
-- (a download, a transformation or a generation), and the step before that, if any. Evaluation
-- runs are left out: fact_evaluation's score_event_id columns trace those.
WITH latest_loads AS (
    SELECT DISTINCT ON (destination, source)
        event_id,
        destination,
        source,
        event_time_utc,
        row_count,
        sha256,
        inputs
    FROM sunstone.provenance_events
    WHERE event_type = 'file_load'
      AND status = 'success'
      AND {NOT_AN_EVALUATION_EVENT_SQL}
    ORDER BY destination, source, event_time_utc DESC
)
SELECT
    load.destination AS loaded_into,
    load.event_time_utc AS loaded_at,
    load.source AS loaded_file,
    load.row_count,
    load.sha256,
    made.event_type AS file_made_by,
    made.event_time_utc AS file_made_at,
    made.source AS file_made_from,
    made.request_parameters AS how_the_file_was_made,
    earlier.event_type AS earlier_step,
    earlier.event_time_utc AS earlier_step_at,
    earlier.source AS earlier_step_source,
    earlier.request_parameters AS earlier_step_parameters
FROM latest_loads AS load
-- A load lists the event that wrote its file; follow that link, then one more.
LEFT JOIN LATERAL unnest(load.inputs) AS made_input(event_id) ON true
LEFT JOIN sunstone.provenance_events AS made
    ON made.event_id = made_input.event_id::uuid
LEFT JOIN LATERAL unnest(made.inputs) AS earlier_input(event_id) ON true
LEFT JOIN sunstone.provenance_events AS earlier
    ON earlier.event_id = earlier_input.event_id::uuid
ORDER BY loaded_into, loaded_file
"""


def read_provenance_trail(conn: Any) -> list[dict[str, Any]]:
    """Where each loaded file came from: its load, the step that made it, and the step before.

    Read from sunstone.provenance_events, so run `sunstone provenance load` after loading to
    bring it up to date. Read-only.
    """
    conn.execute("SET TRANSACTION READ ONLY")
    cursor = conn.execute(PROVENANCE_TRAIL_SQL)
    names = [column.name for column in cursor.description]
    rows = [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]
    logger.info(
        "Read the provenance trail of %d loaded files from sunstone.provenance_events.",
        len(rows),
    )
    return rows


def events_that_wrote_files(
    events_path: Path, file_paths: list[Path]
) -> dict[Path, tuple[str, ...]]:
    """For each file, the IDs of the successful events that wrote it as it is now (same path and
    SHA-256). Reads the events file once, for linking many files at a time."""
    if not events_path.is_file():
        return {path: () for path in file_paths}
    writers: dict[tuple[Path, str], list[str]] = {}
    for event in read_provenance_events(events_path):
        if (
            event.event_type in FILE_WRITING_EVENT_TYPES
            and event.status == "success"
            and event.sha256
            and event.destination
        ):
            writers.setdefault((Path(event.destination).resolve(), event.sha256), []).append(
                event.event_id
            )
    return {
        path: tuple(
            writers.get((path.resolve(), hashlib.sha256(path.read_bytes()).hexdigest()), [])
        )
        for path in file_paths
    }
