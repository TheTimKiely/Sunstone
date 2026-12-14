"""Values from PostgreSQL and metrics.py as JSON, for anything Sunstone sends to an AI model.

Amounts stay exact: a Decimal becomes decimal text, never a floating-point number. Times
become ISO 8601 in UTC. Used by the MCP server and by `sunstone finding ask`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any


def to_json_value(value: Any) -> Any:
    """A value from PostgreSQL or metrics.py as JSON: exact decimal text, UTC ISO 8601 times."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")  # exact, and never in exponent form such as 1E+2
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.UTC)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [to_json_value(item) for item in value]
    if isinstance(value, uuid.UUID | dt.timedelta):
        return str(value)
    raise TypeError(f"Cannot send a {type(value).__name__} to an AI model: {value!r}")
