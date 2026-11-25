"""Real cloud charges: which services count as AI, and reading them read-only."""

from __future__ import annotations

import pytest

from sunstone import reporting
from sunstone.ai_services import is_ai_service


@pytest.mark.parametrize(
    "category,name,expected",
    [
        ("AI and Machine Learning", "Model API", True),
        ("Other", "Amazon Bedrock Service", True),  # AWS files Bedrock under Other
        (None, "Vertex AI", True),  # Google Cloud leaves ServiceCategory empty
        ("Other", "Claude 3 Haiku (Amazon Bedrock Edition)", True),
        ("Storage", "Amazon Simple Storage Service", False),
        (None, None, False),
    ],
)
def test_ai_services_are_found_by_category_or_by_name(category, name, expected):
    assert is_ai_service(category, name) is expected


def test_charges_are_read_read_only_with_a_provider_label(monkeypatch):
    class Cursor:
        description = [type("Column", (), {"name": "source_system"})]

        def fetchall(self):
            return [("aws-focus:bucket/export",), ("gcp-focus:table:project=p",)]

    class Connection:
        statements: list[str] = []

        def execute(self, statement, parameters=None):
            self.statements.append(statement)
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    conn = Connection()
    monkeypatch.setattr(reporting, "connection", lambda: conn)

    rows = reporting.read_provider_charges("2026-11")

    assert conn.statements[0] == "SET TRANSACTION READ ONLY"
    assert [row["provider_label"] for row in rows] == ["AWS", "Google Cloud"]
