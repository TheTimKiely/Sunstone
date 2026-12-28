"""Showing times in local time: the dashboard and the MCP servers use these functions.

PostgreSQL, the raw files and the logs keep every time in UTC. Only what a person reads is
converted, at the moment it is shown. Which zone is "local":

1. SUNSTONE_TIME_ZONE in .env, an IANA name such as America/New_York, when it is set.
2. Otherwise a zone the caller knows, such as that of the dashboard viewer's browser.
3. Otherwise the zone of the computer Sunstone runs on (UTC in most containers).

Only moments are converted: when data was loaded, or how far it reaches. The days and months of
charges stay the UTC days and billing months the providers bill. Many charges cover a whole UTC
day, so they cannot be split at a local midnight, and moving them would put the first day of a
month in the month before, away from the invoice.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AfterValidator

TIME_ZONE_VARIABLE = "SUNSTONE_TIME_ZONE"
LONGEST_ABBREVIATION = 5  # such as AEST; Windows gives long names, such as Eastern Standard Time


def named_zone(name: str) -> ZoneInfo | None:
    """The zone with this IANA name, or None when there is none."""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):  # unknown, malformed, or a folder of zones
        return None


def configured_zone() -> ZoneInfo | None:
    """The zone SUNSTONE_TIME_ZONE names, or None when it is not set. A name that is not a
    time zone raises ValueError: showing another zone's times would mislead."""
    name = os.getenv(TIME_ZONE_VARIABLE, "").strip()
    if not name:
        return None
    zone = named_zone(name)
    if zone is None:
        raise ValueError(
            f"{TIME_ZONE_VARIABLE} is {name!r}, which is not a time zone. Use an IANA name, such "
            "as America/New_York or Europe/London, or remove it to use this computer's zone."
        )
    return zone


def to_local(moment: datetime, zone: ZoneInfo | None = None) -> datetime:
    """The same moment in local time. zone is used when SUNSTONE_TIME_ZONE is not set."""
    if moment.tzinfo is None:
        raise ValueError(f"{moment.isoformat()} has no time zone, so it cannot be converted.")
    return moment.astimezone(configured_zone() or zone)  # None: this computer's zone


def local_today(zone: ZoneInfo | None = None) -> date:
    """Today's date in local time, which "last month" and "this month" are counted from."""
    return to_local(datetime.now(UTC), zone).date()


def zone_label(moment: datetime) -> str:
    """The moment's own zone, as short as it is clear: EST, UTC, or UTC-03:00."""
    name = moment.tzname() or ""
    if name.isalpha() and name.isupper() and len(name) <= LONGEST_ABBREVIATION:
        return name
    offset = moment.strftime("%z")
    return f"UTC{offset[:3]}:{offset[3:5]}"


def local_text(moment: datetime, zone: ZoneInfo | None = None) -> str:
    """The moment in local time to the minute, such as 2026-12-06 20:39 EST."""
    local = to_local(moment, zone)
    return f"{local:%Y-%m-%d %H:%M} {zone_label(local)}"


# A moment in an answer: converted to local time when the answer is built, and sent as ISO 8601
# with its offset from UTC, such as 2026-12-06T20:39:00-05:00.
LocalDatetime = Annotated[datetime, AfterValidator(to_local)]
