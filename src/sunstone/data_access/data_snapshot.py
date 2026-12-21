"""The data snapshot: which version of the loaded data an answer was computed from.

Every load writes an ingestion batch (sunstone.ingestion_batch) and provenance events
(sunstone.provenance_events). The snapshot version is a short hash of how many batches of each
kind of data there are, when each kind was last loaded, and how many provenance events there
are and the latest one's time. Any new load changes it, so a result_id that names a snapshot
says whether its answer may since have changed. Loads of evaluation runs do not count: no spend
or value answer reads them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

SNAPSHOT_VERSION_LENGTH = 12  # hex characters of SHA-256: plenty to tell loads apart

# The kinds of data (ingestion_batch.domain) each kind of answer reads.
COST_DATA = "cost"
OPERATIONS_DATA = "operations"
# Read by `sunstone contract eval-report` only.
EVALUATION_DATA = "evaluation"


@dataclass(frozen=True)
class DataLoads:
    """The loads of one kind of data (an ingestion_batch.domain)."""

    kind: str
    batch_count: int
    last_loaded_at: datetime | None  # UTC


@dataclass(frozen=True)
class DataSnapshot:
    """The version of the loaded data, and when each kind of data was last loaded."""

    version: str
    loads: tuple[DataLoads, ...]
    provenance_event_count: int
    last_provenance_event_at: datetime | None  # UTC

    def last_loaded_at(self, kinds: Iterable[str]) -> datetime | None:
        """When any of these kinds of data was last loaded: the answer's as_of."""
        wanted = set(kinds)
        times = [
            loads.last_loaded_at
            for loads in self.loads
            if loads.kind in wanted and loads.last_loaded_at is not None
        ]
        return max(times, default=None)


def data_snapshot(
    loads: Iterable[DataLoads],
    provenance_event_count: int,
    last_provenance_event_at: datetime | None,
) -> DataSnapshot:
    """The snapshot of these loads, with its version computed from them."""
    ordered = tuple(sorted(loads, key=lambda each: each.kind))
    fingerprint = json.dumps(
        {
            "loads": [
                [each.kind, each.batch_count, _iso(each.last_loaded_at)]
                for each in ordered
                if each.kind != EVALUATION_DATA
            ],
            "provenance_events": [provenance_event_count, _iso(last_provenance_event_at)],
        },
        sort_keys=True,
    )
    version = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:SNAPSHOT_VERSION_LENGTH]
    return DataSnapshot(
        version=version,
        loads=ordered,
        provenance_event_count=provenance_event_count,
        last_provenance_event_at=last_provenance_event_at,
    )


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()
