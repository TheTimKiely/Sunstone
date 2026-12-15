"""A record of each source a service call reads: table or file, rows and bytes.

Every read in the data access layer calls record_source_read. The services' logging decorator
opens recording_source_reads around each service call, so its one log line can list what the
call read without any service passing that information along.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from sunstone.logging_setup import human_size
from sunstone.tracing import note_on_current_step

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceRead:
    """One read: the table, view or file, how many rows, and their size as text."""

    source: str
    rows: int
    size_bytes: int


_reads_of_this_call: ContextVar[list[SourceRead] | None] = ContextVar(
    "sunstone_source_reads", default=None
)


@contextmanager
def recording_source_reads() -> Iterator[list[SourceRead]]:
    """Collect the reads made inside the block, in order. Each thread or task has its own."""
    reads: list[SourceRead] = []
    token = _reads_of_this_call.set(reads)
    try:
        yield reads
    finally:
        _reads_of_this_call.reset(token)


def record_source_read(read: SourceRead, destination: str) -> None:
    """Log one read, note it on the current trace step, and add it to the current call's
    record, if one is open."""
    logger.info(
        "Read %s into %s: %d rows, %s.",
        read.source,
        destination,
        read.rows,
        human_size(read.size_bytes),
    )
    note_on_current_step(
        f"read {read.source}", {"sunstone.rows": read.rows, "sunstone.bytes": read.size_bytes}
    )
    reads = _reads_of_this_call.get()
    if reads is not None:
        reads.append(read)
