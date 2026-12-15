"""The one logging decorator every service wears.

For each call it logs one INFO line: the service, its inputs, the sources it read (tables or
files, with rows and bytes, recorded by the data access layer), the rows and bytes it returned,
and how long it took. A call that fails logs a WARNING line with the same detail and re-raises
the exception unchanged; the adapter logs the traceback.
"""

from __future__ import annotations

import functools
import inspect
import logging
import time
from collections.abc import Callable
from enum import Enum
from typing import Any, ParamSpec, TypeVar

from pydantic import BaseModel

from sunstone.data_access.source_reads import SourceRead, recording_source_reads
from sunstone.logging_setup import human_size

logger = logging.getLogger(__name__)

P = ParamSpec("P")
ResultT = TypeVar("ResultT", bound=BaseModel)
# Inputs that are where data comes from, not what was asked: left out of the log line.
NOT_LOGGED_AS_INPUTS = frozenset({"data"})


def _loggable(value: Any) -> str:
    if isinstance(value, Enum):
        return repr(value.value)
    return repr(value)


def describe_reads(reads: list[SourceRead]) -> str:
    """The sources read, each once, with their rows and bytes added up."""
    if not reads:
        return "no data sources"
    totals: dict[str, list[int]] = {}
    for read in reads:
        rows_and_bytes = totals.setdefault(read.source, [0, 0])
        rows_and_bytes[0] += read.rows
        rows_and_bytes[1] += read.size_bytes
    return "; ".join(
        f"{source} ({rows:,} rows, {human_size(size_bytes)})"
        for source, (rows, size_bytes) in totals.items()
    )


def rows_returned(result: BaseModel) -> int:
    """The rows in the answer: its rows list if it has one, otherwise one."""
    rows = getattr(getattr(result, "answer", None), "rows", None)
    return len(rows) if isinstance(rows, list) else 1


def logged_service_call(service: Callable[P, ResultT]) -> Callable[P, ResultT]:
    """Log each call of the service: inputs, sources read, rows and bytes returned, time."""
    signature = inspect.signature(service)

    @functools.wraps(service)
    def logged(*args: P.args, **kwargs: P.kwargs) -> ResultT:
        bound = signature.bind(*args, **kwargs)
        inputs = ", ".join(
            f"{name}={_loggable(value)}"
            for name, value in bound.arguments.items()
            if name not in NOT_LOGGED_AS_INPUTS
        )
        started = time.perf_counter()
        with recording_source_reads() as reads:
            try:
                result = service(*args, **kwargs)
            except Exception:
                logger.warning(
                    "Service %s(%s) failed after %.2f seconds, having read %s.",
                    service.__name__,
                    inputs,
                    time.perf_counter() - started,
                    describe_reads(reads),
                )
                raise
        logger.info(
            "Service %s(%s): read %s; returned %d rows, %s, as result %s, in %.2f seconds.",
            service.__name__,
            inputs,
            describe_reads(reads),
            rows_returned(result),
            human_size(len(result.model_dump_json().encode("utf-8"))),
            getattr(result, "result_id", "(no result ID)"),
            time.perf_counter() - started,
        )
        return result

    return logged
