from decimal import Decimal

import pytest

from sunstone.metrics import (
    capacity_hours_released,
    capacity_value,
    cost_per_successful_outcome,
    expected_loss,
    risk_adjusted_net_value,
    roi,
    total_cost,
)


def test_total_cost_preserves_credits():
    assert total_cost(["1.25", "2.75", "-0.50"]) == Decimal("3.50")


def test_cost_per_successful_outcome():
    assert cost_per_successful_outcome("9", 3) == Decimal("3")
    assert cost_per_successful_outcome("9", 0) is None


def test_capacity_is_not_forced_positive():
    assert capacity_hours_released(10, 4, 100) == Decimal("10")
    assert capacity_hours_released(4, 10, 100) == Decimal("-10")


def test_capacity_value():
    assert capacity_value("10", "45") == Decimal("450")


def test_roi_uses_realized_value():
    assert roi(150, 100) == Decimal("0.5")
    assert roi(100, 0) is None


def test_expected_loss_probability_validation():
    assert expected_loss("0.02", "10000") == Decimal("200.00")
    with pytest.raises(ValueError):
        expected_loss("1.1", "100")


def test_risk_adjusted_net_value():
    assert risk_adjusted_net_value(1000, 300, 100, 50) == Decimal("750")
