"""The one logging decorator every service wears.

For each call it logs one INFO line: the service, its inputs, the sources it read (tables or
files, with rows and bytes, recorded by the data access layer), the rows and bytes it returned,
and how long it took. A call that fails logs a WARNING line with the same detail and re-raises
the exception unchanged; the adapter logs the traceback.

The call is also a trace step, "service <name>", with the same inputs and the answer's result
ID, rows and bytes (sunstone.tracing). It costs almost nothing when tracing is off.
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
from sunstone.tracing import label_current_step, traced_step

logger = logging.getLogger(__name__)

P = ParamSpec("P")
ResultT = TypeVar("ResultT", bound=BaseModel)
# Inputs that are where data comes from, not what was asked: left out of the log line.
NOT_LOGGED_AS_INPUTS = frozenset({"data"})


def _loggable(value: Any) -> str:
    if isinstance(value, Enum):
        return repr(value.value)
    return repr(value)


def _attribute_value(value: Any) -> str | bool | int | float:
    """An input as a trace attribute: an enum's value, a plain value as it is, else its repr."""
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str | bool | int | float):
        return value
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
        input_attributes = {
            f"sunstone.input.{name}": _attribute_value(value)
            for name, value in bound.arguments.items()
            if name not in NOT_LOGGED_AS_INPUTS and value is not None
        }
        started = time.perf_counter()
        with (
            traced_step(f"service {service.__name__}", input_attributes),
            recording_source_reads() as reads,
        ):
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
            size_bytes = len(result.model_dump_json().encode("utf-8"))
            result_id = getattr(result, "result_id", None)
            label_current_step("sunstone.rows_returned", rows_returned(result))
            label_current_step("sunstone.bytes_returned", size_bytes)
            if result_id is not None:
                label_current_step("sunstone.result_id", result_id)
        logger.info(
            "Service %s(%s): read %s; returned %d rows, %s, as result %s, in %.2f seconds.",
            service.__name__,
            inputs,
            describe_reads(reads),
            rows_returned(result),
            human_size(size_bytes),
            result_id or "(no result ID)",
            time.perf_counter() - started,
        )
        return result

    return logged
