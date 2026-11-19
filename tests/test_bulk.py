from unittest.mock import Mock

import pytest

from bulk_fakes import RecordingConnection
from sunstone.bulk import bulk_upsert


@pytest.mark.parametrize("count", [1, 10000])
def test_sql_round_trips_are_constant_as_row_count_grows(count):
    conn = RecordingConnection()
    rows = (
        {"usage_id": str(index), "use_case_id": "UC", "workload_id": "WL", "provider": "gcp"}
        for index in range(count)
    )
    assert (
        bulk_upsert(
            conn,
            "fact_ai_usage",
            ["usage_id", "use_case_id", "workload_id", "provider"],
            rows,
            id_column="usage_id",
            dimensions=True,
            provider_column="provider",
        )
        == count
    )
    # One typed staging DDL, two dimension registrations, one target upsert.
    # The COPY stream itself is one additional database operation.
    assert conn.execute.call_count == 4
    assert len(conn.copies) == 1
    assert len(conn.copies[0]["rows"]) == count
    queries = [call.args[0] for call in conn.execute.call_args_list]
    assert sum("INSERT INTO sunstone.fact_ai_usage" in query for query in queries) == 1
    assert "ON COMMIT DROP" in queries[0]
    assert "WITH NO DATA" in queries[0]
    assert "DISTINCT ON (workload_id)" in queries[2]
    assert "_source_row_number" in queries[2]
    conn.commit.assert_not_called()  # The enclosing import owns atomicity.


def test_empty_bulk_does_not_create_staging_or_touch_dimensions():
    conn = RecordingConnection()
    assert bulk_upsert(conn, "fact_cost", ["cost_id"], [], id_column="cost_id") == 0
    conn.execute.assert_not_called()
    conn.cursor.assert_not_called()


@pytest.mark.parametrize(
    "table,column", [("fact_cost; DROP TABLE x", "cost_id"), ("fact_cost", "cost_id)")]
)
def test_internal_identifiers_cannot_be_injected(table, column):
    conn = RecordingConnection()
    with pytest.raises(ValueError, match="identifier"):
        bulk_upsert(conn, table, [column], [{column: "one"}], id_column=column)
    conn.execute.assert_not_called()


def test_autocommit_is_rejected_before_staging():
    conn = RecordingConnection(autocommit=True)
    with pytest.raises(ValueError, match="autocommit=False"):
        bulk_upsert(conn, "fact_cost", ["cost_id"], [{"cost_id": "one"}], id_column="cost_id")
    conn.execute.assert_not_called()
