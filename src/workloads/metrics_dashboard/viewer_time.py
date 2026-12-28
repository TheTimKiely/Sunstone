"""Times as the person viewing the dashboard reads them: in their browser's time zone, unless
SUNSTONE_TIME_ZONE sets one for everybody (sunstone.local_time)."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from sunstone import local_time


def browser_zone() -> ZoneInfo | None:
    """The viewer's browser's zone, or None when the browser does not say."""
    name = st.context.timezone
    return local_time.named_zone(name) if isinstance(name, str) and name else None


def viewer_text(moment: datetime) -> str:
    """The moment in the viewer's time, such as 2026-12-06 20:39 EST."""
    return local_time.local_text(moment, browser_zone())


def viewer_date(moment: datetime) -> date:
    """The day the moment falls on for the viewer."""
    return local_time.to_local(moment, browser_zone()).date()


def viewer_today() -> date:
    return local_time.local_today(browser_zone())


def with_viewer_times(frame: pd.DataFrame) -> pd.DataFrame:
    """A copy of the table with every column of times as text in the viewer's time. A missing
    time stays missing."""
    shown = frame.copy()
    for column in frame.select_dtypes("datetimetz").columns:
        shown[column] = [None if pd.isna(each) else viewer_text(each) for each in frame[column]]
    return shown
