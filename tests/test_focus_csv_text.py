"""How FOCUS values are written as CSV text, by both the AWS and the Google Cloud downloads."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest

from sunstone.focus_dataset import focus_csv_bytes, focus_csv_text


class BigQueryLikeRecord:
    """A nested record that, like a BigQuery row, offers items() but is not a dict."""

    def items(self) -> list[tuple[str, Any]]:
        return [("Amount", Decimal("-0.0012")), ("Type", "PROMOTION")]


@pytest.mark.parametrize(
    ("value", "expected_text"),
    [
        pytest.param(None, "", id="no value"),
        pytest.param(3.3e-05, "0.000033", id="float in plain notation"),
        pytest.param(Decimal("0.000033000"), "0.000033000", id="decimal kept exactly"),
        pytest.param(Decimal("1E-7"), "0.0000001", id="decimal never scientific"),
        pytest.param(
            datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc),
            "2026-11-01T07:00:00Z",
            id="UTC timestamp",
        ),
        pytest.param(
            datetime(2026, 11, 1, 7, 0),
            "2026-11-01T07:00:00Z",
            id="timestamp without a zone is UTC",
        ),
        pytest.param({"team": "ai-platform"}, '{"team": "ai-platform"}', id="map as JSON object"),
        pytest.param({"Amount": Decimal("0.5")}, '{"Amount": "0.5"}', id="nested decimal as text"),
        pytest.param(
            BigQueryLikeRecord(),
            '{"Amount": "-0.0012", "Type": "PROMOTION"}',
            id="record as JSON object",
        ),
        pytest.param([1, 2.5], "[1, 2.5]", id="list as JSON"),
        pytest.param("Amazon Bedrock", "Amazon Bedrock", id="text unchanged"),
        pytest.param(42, "42", id="whole number"),
    ],
)
def test_focus_csv_text(value: Any, expected_text: str) -> None:
    assert focus_csv_text(value) == expected_text


def test_a_value_that_is_not_a_finite_number_is_refused() -> None:
    with pytest.raises(ValueError, match="finite number"):
        focus_csv_text(float("nan"))


def test_focus_csv_bytes_writes_a_header_and_one_line_per_row() -> None:
    rows = [
        {"ServiceName": "Vertex AI", "BilledCost": Decimal("0.01")},
        {"ServiceName": "Amazon S3", "BilledCost": None},
    ]

    assert focus_csv_bytes(["ServiceName", "BilledCost"], rows) == (
        b"ServiceName,BilledCost\r\nVertex AI,0.01\r\nAmazon S3,\r\n"
    )
