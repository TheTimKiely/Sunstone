"""Fixtures shared by every test module."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from sunstone.logging_setup import remove_logging_handlers
from sunstone.provenance import ProvenanceRun

# Not a valid connection string, so psycopg refuses it before any network attempt: a test
# that tries the database fails at once (a refused port can take seconds on Windows).
UNREACHABLE_DATABASE_URL = "tests-never-use-the-real-database"


@pytest.fixture(autouse=True)
def isolated_log_and_provenance_files(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Keep test runs out of the real logs/sunstone.log and data/provenance/events.jsonl.

    Every CLI command configures logging, and commands that retrieve data
    record provenance events, so without this the tests would write to the
    developer's own files. A separate folder (not tmp_path) keeps these files
    out of folders that tests inspect. The log file is released after each test.
    """
    isolated_dir = tmp_path_factory.mktemp("logs-and-provenance")
    # Never the developer's own database: any test that reaches PostgreSQL without its own
    # fake or disposable database fails to connect instead. .env does not override this,
    # because load_dotenv keeps variables that are already set.
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    # The same times on every computer; tests of local time set their own zone.
    monkeypatch.setenv("SUNSTONE_TIME_ZONE", "UTC")
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(isolated_dir))
    monkeypatch.setenv("SUNSTONE_PROVENANCE_EVENTS_PATH", str(isolated_dir / "events.jsonl"))
    yield
    remove_logging_handlers()


@pytest.fixture
def provenance_run() -> ProvenanceRun:
    """A provenance run whose events go to the isolated events file set up above."""
    return ProvenanceRun.start(Path(os.environ["SUNSTONE_PROVENANCE_EVENTS_PATH"]))
