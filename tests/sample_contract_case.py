"""A copy of the sample contract case, CASE-001, for tests of the evaluation.

The real case's folder also holds what people and evaluation runs add to it: the reviewer's
decisions about wordings, in case.toml, and the judge's saved decisions. A test that copied those
would give another result each time they changed, so the copy has a case.toml of its own.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from sunstone.config import REPO_ROOT

SAMPLE_CASE = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"
CASE_TOML = """\
id = "CASE-001"
title = "Seat prices and Model API token prices"
what_it_tests = "Unit prices."
source = "Fictional."
packet_files = ["order_form.md"]
reviewed_by = "Test Reviewer"
reviewed_on = 2026-12-20
"""


def copy_sample_case(directory: Path, more_case_toml: str = "") -> Path:
    """Write the case into a new folder in directory, and return the folder. more_case_toml,
    such as the reviewer's decisions, goes at the end of its case.toml."""
    folder = directory / SAMPLE_CASE.name
    folder.mkdir(parents=True)
    for name in ("order_form.md", "expected_extraction.json"):
        shutil.copyfile(SAMPLE_CASE / name, folder / name)
    (folder / "case.toml").write_text(CASE_TOML + more_case_toml, encoding="utf-8")
    return folder
