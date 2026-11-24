"""Tests for the allocation rules file and the allocation coverage metric."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from sunstone.cost_allocation import ALLOCATION_RULES_PATH, read_allocation_rules
from sunstone.metrics import (
    COST_BASIS_BILLED,
    COST_BASIS_USAGE_BEFORE_CREDITS,
    allocation_coverage,
)


def test_the_committed_rules_file_is_valid() -> None:
    use_cases, rules = read_allocation_rules(ALLOCATION_RULES_PATH)

    assert [use_case["use_case_id"] for use_case in use_cases] == ["UC-SUPPORT-03"]
    assert len({rule["priority"] for rule in rules}) == len(rules)
    assert all(rule["valid_from"] == date(2026, 11, 1) for rule in rules)


def _write_rules(tmp_path: Path, rule_text: str) -> Path:
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(rule_text, encoding="utf-8")
    return rules_path


def test_a_rule_without_a_match_field_is_refused(tmp_path: Path) -> None:
    rules_path = _write_rules(
        tmp_path,
        """
[[rules]]
allocation_rule_id = "everything"
priority = 1
description = "Matches every charge."
division_id = "DIV-ENG"
valid_from = 2026-11-01
""",
    )
    with pytest.raises(ValueError, match="'everything' needs at least one match field"):
        read_allocation_rules(rules_path)


def test_a_misspelled_field_is_refused(tmp_path: Path) -> None:
    rules_path = _write_rules(
        tmp_path,
        """
[[rules]]
allocation_rule_id = "typo"
priority = 1
description = "Misspells a match field."
match_service = "AWS Lambda"
division_id = "DIV-ENG"
valid_from = 2026-11-01
""",
    )
    with pytest.raises(ValueError, match=r"unknown fields \['match_service'\]"):
        read_allocation_rules(rules_path)


def _charge(provider: str, category: str, amount: str, method: str) -> dict:
    return {
        "provider_name": provider,
        "charge_category": category,
        "billed_cost": Decimal(amount),
        "effective_cost": Decimal(amount),
        "billing_currency": "USD",
        "allocation_method": method,
        "is_shared_platform": False,
    }


CHARGES = [
    _charge("AWS", "Usage", "6", "tag"),
    _charge("AWS", "Usage", "3", "rule"),
    _charge("AWS", "Usage", "1", "untagged"),
    _charge("Google Cloud", "Usage", "2", "untagged"),
    _charge("Google Cloud", "Credit", "-2", "untagged"),
]


def test_coverage_on_usage_before_credits_gives_shares_per_provider() -> None:
    coverage = {
        row["Provider"]: row
        for row in allocation_coverage(CHARGES, COST_BASIS_USAGE_BEFORE_CREDITS)
    }

    assert coverage["All providers"]["Total"] == Decimal("12")
    assert coverage["All providers"]["Allocated by tag share"] == Decimal("0.5")
    assert coverage["AWS"]["Allocated by rule share"] == Decimal("0.3")
    assert coverage["AWS"]["Untagged share"] == Decimal("0.1")
    assert coverage["Google Cloud"]["Untagged"] == Decimal("2")


def test_coverage_shares_are_none_when_credits_cancel_billed_cost() -> None:
    coverage = {row["Provider"]: row for row in allocation_coverage(CHARGES, COST_BASIS_BILLED)}

    assert coverage["Google Cloud"]["Total"] == Decimal("0")
    assert coverage["Google Cloud"]["Untagged share"] is None


def test_coverage_shares_are_none_when_a_part_is_negative() -> None:
    charges = [
        _charge("Google Cloud", "Usage", "1.00", "rule"),
        _charge("Google Cloud", "Usage", "-0.10", "untagged"),  # a free-tier discount row
    ]
    coverage = allocation_coverage(charges, COST_BASIS_USAGE_BEFORE_CREDITS)[0]

    assert coverage["Total"] == Decimal("0.90")
    assert coverage["Allocated by rule share"] is None
    assert coverage["Untagged"] == Decimal("-0.10")


def test_coverage_refuses_mixed_currencies() -> None:
    euro_charge = {**CHARGES[0], "billing_currency": "EUR"}
    with pytest.raises(ValueError, match="mix billing currencies"):
        allocation_coverage([CHARGES[0], euro_charge], COST_BASIS_BILLED)
