"""Loading contract evaluation cases: what a case holds, and which cases are skipped and why."""

from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_evaluation.cases import load_evaluation_cases  # noqa: E402
from sunstone.contract_evaluation.scoring import score_extraction  # noqa: E402

CASES_DIRECTORY = REPO_ROOT / "evals" / "contract_extraction"
SAMPLE_CASE = CASES_DIRECTORY / "CASE-001-seat-pricing"
CASE_TOML = """
id = "{case_id}"
title = "Seat prices"
what_it_tests = "Unit prices."
source = "Fictional."
packet_files = ["order_form.md"]
reviewed_by = "Test Reviewer"
reviewed_on = 2026-12-20
"""


def write_case(directory: Path, case_id: str = "CASE-001", case_toml: str = CASE_TOML) -> Path:
    """A valid case made from the sample's packet and reviewed answer."""
    folder = directory / f"{case_id}-seats"
    folder.mkdir()
    for name in ("order_form.md", "expected_extraction.json"):
        shutil.copyfile(SAMPLE_CASE / name, folder / name)
    (folder / "case.toml").write_text(case_toml.format(case_id=case_id), encoding="utf-8")
    return folder


def test_a_case_holds_its_reviewed_answer_and_the_checksum_of_every_file(tmp_path: Path):
    folder = write_case(tmp_path)
    (folder / "notes.md").write_text("not sent to the model", encoding="utf-8")

    loaded = load_evaluation_cases(tmp_path)

    assert loaded.skipped == ()
    (case,) = loaded.cases
    assert (case.case_id, case.reviewed_by, case.reviewed_on) == (
        "CASE-001",
        "Test Reviewer",
        date(2026, 12, 20),
    )
    assert case.packet_paths == (folder / "order_form.md",)
    assert case.file_sha256 == {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir()
    }
    assert len(case.file_sha256) == 4
    assert score_extraction(case.reviewed_answer, case.reviewed_answer).fully_correct


def test_the_judges_saved_decisions_are_not_one_of_the_cases_files(tmp_path: Path):
    """A run changes them, so counting them would make an unchanged case look changed. The run
    records their checksum on its own."""
    folder = write_case(tmp_path)
    (before,) = load_evaluation_cases(tmp_path).cases

    (folder / "judge_decisions.json").write_text("{}", encoding="utf-8")

    (after,) = load_evaluation_cases(tmp_path).cases
    assert after.file_sha256 == before.file_sha256


def change(folder: Path, name: str, old: str, new: str) -> None:
    text = (folder / name).read_text(encoding="utf-8")
    assert old in text
    (folder / name).write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "old", "new", "reason"),
    [
        ("case.toml", 'reviewed_by = "Test Reviewer"', 'reviewed_by = ""', "not been reviewed"),
        ("case.toml", "reviewed_on = 2026-12-20", "", "not been reviewed"),
        ("case.toml", "title =", "titel =", "titel"),
        ("case.toml", 'id = "CASE-001"', 'id = "CASE-002"', "folder's name"),
        ("case.toml", '"order_form.md"', '"price_list.md"', "price_list.md"),
        ("case.toml", '"order_form.md"', '"../order_form.md"', "file name"),
        ("case.toml", '"order_form.md"', '"expected_extraction.json"', "sent to the model"),
        ("case.toml", "id =", "id", "case.toml"),
        ("expected_extraction.json", '"USD"', '"dollars"', "ISO 4217"),
        ("expected_extraction.json", "due net 30 from", "due within 30 of", "is not on page 1"),
        ("expected_extraction.json", "{", "", "expected_extraction.json"),
    ],
)
def test_an_invalid_or_unreviewed_case_is_skipped_with_its_reason(
    tmp_path: Path, name: str, old: str, new: str, reason: str
):
    change(write_case(tmp_path), name, old, new)
    write_case(tmp_path, "CASE-002")

    loaded = load_evaluation_cases(tmp_path)

    assert [case.case_id for case in loaded.cases] == ["CASE-002"]
    (skipped,) = loaded.skipped
    assert skipped.folder_name == "CASE-001-seats"
    assert reason in skipped.reason


@pytest.mark.parametrize("name", ["case.toml", "expected_extraction.json"])
def test_a_case_with_a_file_missing_is_skipped(tmp_path: Path, name: str):
    (write_case(tmp_path) / name).unlink()

    (skipped,) = load_evaluation_cases(tmp_path).skipped

    assert f"has no {name}" in skipped.reason


def test_accepted_wordings_must_be_for_a_wording_in_the_reviewed_answer(tmp_path: Path):
    accepted = """
[[accepted_wordings]]
field = "applies_to"
reviewed = "{reviewed}"
accepted = ["Subscription Fees"]
"""
    write_case(
        tmp_path,
        "CASE-001",
        CASE_TOML + accepted.replace("{reviewed}", "Subscription Fees (AI Assistant Seats)"),
    )
    write_case(tmp_path, "CASE-002", CASE_TOML + accepted.replace("{reviewed}", "Seat fees"))

    loaded = load_evaluation_cases(tmp_path)

    (case,) = loaded.cases
    assert case.accepted_wordings[0].accepted == ["Subscription Fees"]
    assert "'Seat fees'" in loaded.skipped[0].reason


REJECTED = """
[[rejected_wordings]]
field = "applies_to"
rejected = ["{rejected}"]
"""
ACCEPTED_ALL_FEES = """
[[accepted_wordings]]
field = "applies_to"
reviewed = "Usage Fees (Model API)"
accepted = ["All fees"]
"""


def test_wordings_the_reviewer_rejects_mean_none_of_the_reviewed_ones(tmp_path: Path):
    write_case(tmp_path, "CASE-001", CASE_TOML + REJECTED.replace("{rejected}", "all fees"))

    (case,) = load_evaluation_cases(tmp_path).cases

    assert case.rejected_wordings[0].rejected == ["all fees"]
    assert [
        (meaning.field, meaning.model_wording, meaning.reviewed_wording, meaning.decided_by.value)
        for meaning in case.reviewer_meanings
    ] == [("applies_to", "all fees", None, "reviewer")]


def test_a_rejected_wording_cannot_also_be_accepted_or_be_a_reviewed_wording(tmp_path: Path):
    write_case(
        tmp_path,
        "CASE-001",
        CASE_TOML + ACCEPTED_ALL_FEES + REJECTED.replace("{rejected}", "all  FEES"),
    )
    write_case(
        tmp_path,
        "CASE-002",
        CASE_TOML + REJECTED.replace("{rejected}", "usage fees (model api)"),
    )

    loaded = load_evaluation_cases(tmp_path)

    assert loaded.cases == ()
    both, reviewed = (skipped.reason for skipped in loaded.skipped)
    assert "rejected_wordings" in both and "is also accepted" in both
    assert "rejected_wordings" in reviewed and "is in expected_extraction.json" in reviewed


def test_two_cases_with_one_id_are_an_error(tmp_path: Path):
    shutil.copytree(write_case(tmp_path), tmp_path / "CASE-001-again")

    with pytest.raises(ValueError, match="CASE-001-again, CASE-001-seats"):
        load_evaluation_cases(tmp_path)


def test_a_folder_that_does_not_exist_is_an_error(tmp_path: Path):
    with pytest.raises(NotADirectoryError):
        load_evaluation_cases(tmp_path / "missing")


def test_every_committed_case_is_valid_or_only_waiting_for_its_review():
    loaded = load_evaluation_cases(CASES_DIRECTORY)

    assert loaded.cases or loaded.skipped
    assert [
        skipped for skipped in loaded.skipped if "not been reviewed" not in skipped.reason
    ] == []
