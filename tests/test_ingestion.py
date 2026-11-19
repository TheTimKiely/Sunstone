import csv
import hashlib
import io
from pathlib import Path
from bulk_fakes import RecordingConnection as Mock, mapped_inserts
from uuid import UUID

import pytest

from sunstone.config import REPO_ROOT
from sunstone.ingestion import (
    TRANSFORMATION_VERSIONS,
    ingest_cost,
    ingest_labor,
    ingest_usage,
)


SAMPLE = REPO_ROOT / "data" / "sample"
DOMAINS = [
    ("usage", ingest_usage, "ai_usage.csv", "fact_ai_usage", 3),
    ("cost", ingest_cost, "focus_cost.csv", "fact_cost", 3),
    ("labor", ingest_labor, "labor.csv", "fact_labor", 6),
]


@pytest.fixture(params=DOMAINS, ids=lambda case: case[0])
def domain(request):
    return request.param


def inserts(conn, table):
    return mapped_inserts(conn, table)


def test_import_records_batch_metadata_and_links_every_fact(domain):
    name, ingest, filename, table, count = domain
    path = SAMPLE / filename
    conn = Mock()

    assert ingest(conn, path) == count

    [(batch_sql, batch)] = inserts(conn, "ingestion_batch")
    assert batch["domain"] == name
    assert batch["source_filename"] == filename
    assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert batch["record_count"] == count
    assert batch["transformation_version"] == TRANSFORMATION_VERSIONS[name]
    assert isinstance(batch["ingestion_batch_id"], UUID)
    assert batch["ingestion_batch_id"].version == 4
    facts = inserts(conn, table)
    assert len(facts) == count
    for sql, parameters in facts:
        assert parameters["ingestion_batch_id"] == batch["ingestion_batch_id"]
        assert "ingestion_batch_id = EXCLUDED.ingestion_batch_id" in sql
    conn.commit.assert_called_once_with()
    conn.rollback.assert_not_called()


def test_reimport_uses_new_batch_and_keeps_previous_batch(domain):
    _, ingest, filename, table, count = domain
    conn = Mock()

    ingest(conn, SAMPLE / filename)
    ingest(conn, SAMPLE / filename)

    batches = [parameters for _, parameters in inserts(conn, "ingestion_batch")]
    assert len(batches) == 2
    assert batches[0]["ingestion_batch_id"] != batches[1]["ingestion_batch_id"]
    assert batches[0]["source_sha256"] == batches[1]["source_sha256"]
    assert all(
        row["ingestion_batch_id"] == batches[1]["ingestion_batch_id"]
        for _, row in inserts(conn, table)[count:]
    )
    assert conn.commit.call_count == 2
    assert not any("DELETE" in call.args[0] for call in conn.execute.call_args_list)


def test_changed_file_reimport_replaces_source_attribution(domain, tmp_path):
    name, ingest, filename, table, count = domain
    path = tmp_path / filename
    path.write_bytes((SAMPLE / filename).read_bytes())
    conn = Mock()
    ingest(conn, path)

    reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
    rows = list(reader)
    use_case_column = "x_SunstoneUseCaseId" if name == "cost" else "use_case_id"
    rows[0].update(
        {
            use_case_column: "UC-CORRECTED",
            "source_system": "corrected-source",
            "source_record_id": "corrected-record",
            "evidence_class": "BENCHMARK",
        }
    )
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    ingest(conn, path)

    batches = [parameters for _, parameters in inserts(conn, "ingestion_batch")]
    assert batches[0]["source_sha256"] != batches[1]["source_sha256"]
    sql, updated = inserts(conn, table)[count]
    for field, expected in {
        "use_case_id": "UC-CORRECTED",
        "source_system": "corrected-source",
        "source_record_id": "corrected-record",
        "evidence_class": "BENCHMARK",
    }.items():
        assert updated[field] == expected
        assert f"{field} = EXCLUDED.{field}" in sql
    assert updated["ingestion_batch_id"] == batches[1]["ingestion_batch_id"]


def test_hash_preserves_bom_and_original_line_endings(domain, tmp_path):
    _, ingest, filename, _, count = domain
    path = tmp_path / filename
    original = (SAMPLE / filename).read_bytes().decode("utf-8-sig")
    data = b"\xef\xbb\xbf" + original.replace("\r\n", "\n").replace("\n", "\r\n").encode()
    path.write_bytes(data)
    conn = Mock()

    assert ingest(conn, path) == count

    [(_, batch)] = inserts(conn, "ingestion_batch")
    assert batch["source_sha256"] == hashlib.sha256(data).hexdigest()
    assert batch["source_sha256"] != hashlib.sha256(data.decode("utf-8-sig").encode()).hexdigest()


def test_validation_hash_and_rows_share_one_snapshot(domain, tmp_path):
    _, ingest, filename, table, count = domain
    path = tmp_path / filename
    original = (SAMPLE / filename).read_bytes()
    path.write_bytes(original)
    conn = Mock()

    def mutate_source_after_batch_insert(sql, parameters=None):
        if "INSERT INTO sunstone.ingestion_batch" in sql:
            path.write_bytes(b"replaced,after,validation\n")

    conn.execute.side_effect = mutate_source_after_batch_insert

    assert ingest(conn, path) == count

    [(_, batch)] = inserts(conn, "ingestion_batch")
    assert batch["source_sha256"] == hashlib.sha256(original).hexdigest()
    assert len(inserts(conn, table)) == count
    assert path.read_bytes() != original


def test_header_only_file_records_a_zero_row_batch(domain, tmp_path):
    _, ingest, filename, table, _ = domain
    path = tmp_path / filename
    path.write_bytes((SAMPLE / filename).read_bytes().splitlines(keepends=True)[0])
    conn = Mock()

    assert ingest(conn, path) == 0

    [(_, batch)] = inserts(conn, "ingestion_batch")
    assert batch["record_count"] == 0
    assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert inserts(conn, table) == []
    conn.commit.assert_called_once_with()


def test_validation_failure_does_not_start_a_batch(domain, tmp_path):
    _, ingest, filename, _, _ = domain
    path = tmp_path / filename
    path.write_text("unrelated_column\ninvalid\n", encoding="utf-8")
    conn = Mock()

    with pytest.raises(ValueError, match="Missing required columns"):
        ingest(conn, path)

    conn.execute.assert_not_called()
    conn.commit.assert_not_called()


@pytest.mark.parametrize("failure_stage", ["ingestion_batch", "dim_use_case", "fact"])
def test_database_failure_rolls_back_entire_import(domain, failure_stage):
    _, ingest, filename, table, _ = domain
    conn = Mock()
    failure_table = table if failure_stage == "fact" else failure_stage
    failure = RuntimeError("write failed")

    def fail(sql, parameters=None):
        if f"INSERT INTO sunstone.{failure_table} (" in sql:
            raise failure

    conn.execute.side_effect = fail

    with pytest.raises(RuntimeError, match="write failed") as caught:
        ingest(conn, SAMPLE / filename)

    assert caught.value is failure
    conn.commit.assert_not_called()
    conn.rollback.assert_called_once_with()
    if failure_stage == "fact":
        assert len(conn.copies) == 1
        assert len(inserts(conn, table)) > 1  # All rows staged before the one failing merge.
        assert (
            sum(
                f"INSERT INTO sunstone.{table} (" in call.args[0]
                for call in conn.execute.call_args_list
            )
            == 1
        )


def test_commit_failure_rolls_back_import(domain):
    _, ingest, filename, _, _ = domain
    conn = Mock()
    conn.commit.side_effect = RuntimeError("commit failed")

    with pytest.raises(RuntimeError, match="commit failed"):
        ingest(conn, SAMPLE / filename)

    conn.rollback.assert_called_once_with()


def test_interrupted_copy_rolls_back_batch_before_dimensions_or_facts(domain):
    _, ingest, filename, table, _ = domain
    conn = Mock()
    cursor = conn.cursor.return_value.__enter__.return_value
    copy_factory = cursor.copy.side_effect

    def interrupted(sql):
        manager = copy_factory(sql)
        write = manager.__enter__.return_value.write_row
        original = write.side_effect

        def append(row):
            if write.call_count == 2:
                raise OSError("COPY stream interrupted")
            original(row)

        write.side_effect = append
        return manager

    cursor.copy.side_effect = interrupted
    with pytest.raises(OSError, match="COPY stream interrupted"):
        ingest(conn, SAMPLE / filename)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
    assert len(conn.copies[0]["rows"]) == 1
    assert not any(
        "INSERT INTO sunstone.dim_" in call.args[0] for call in conn.execute.call_args_list
    )
    assert inserts(conn, table) == []


def test_autocommit_rejected_before_writing_a_csv_batch(domain):
    _, ingest, filename, _, _ = domain
    conn = Mock(autocommit=True)
    with pytest.raises(ValueError, match="autocommit=False"):
        ingest(conn, SAMPLE / filename)
    conn.execute.assert_not_called()


@pytest.mark.parametrize(
    "ingest,filename,json_column",
    [(ingest_usage, "ai_usage.csv", "metadata_json"), (ingest_cost, "focus_cost.csv", "Tags")],
)
def test_transformation_failure_rolls_back_batch_and_prior_rows(
    ingest, filename, json_column, tmp_path
):
    reader = csv.DictReader(io.StringIO((SAMPLE / filename).read_text(encoding="utf-8-sig")))
    rows = list(reader)
    rows[1][json_column] = "[]"
    path = tmp_path / filename
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    conn = Mock()

    with pytest.raises(ValueError, match="JSON field must contain an object"):
        ingest(conn, path)

    assert len(inserts(conn, "ingestion_batch")) == 1
    conn.commit.assert_not_called()
    conn.rollback.assert_called_once_with()
