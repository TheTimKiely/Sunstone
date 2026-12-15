"""The metric catalog: one validated file, the single source of metric definitions."""

import pytest

from sunstone.metric_core.metric_catalog import metric_catalog, read_metric_catalog
from sunstone.metric_core.results import EvidenceGrade, ValueStatus

REQUIRED_TEXT = ("title", "plain_meaning", "formula", "unit", "owner")


def test_every_metric_has_a_meaning_formula_unit_owner_and_version():
    catalog = metric_catalog()

    assert catalog.metrics
    for metric in catalog.metrics.values():
        for field in REQUIRED_TEXT:
            assert getattr(metric, field).strip(), f"{metric.name} has no {field}"
        assert metric.version >= 1


def test_value_figures_carry_the_agreed_evidence_grade_and_status():
    catalog = metric_catalog()

    assert catalog.get("value_created").evidence_grade is EvidenceGrade.MEASURED
    assert catalog.get("value_captured").evidence_grade is EvidenceGrade.ESTIMATED
    assert catalog.get("value_captured").value_status is ValueStatus.REALIZED
    assert catalog.get("margin_of_extra_customers_renewed").value_status is ValueStatus.PROJECTED


def test_an_entry_with_a_missing_field_is_refused_by_name(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_text(
        '[metrics.broken]\ntitle = "Broken"\nplain_meaning = "x"\nunit = "USD"\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="broken"):
        read_metric_catalog(path)


def test_an_unknown_metric_name_is_a_key_error():
    with pytest.raises(KeyError):
        metric_catalog().get("happiness")
