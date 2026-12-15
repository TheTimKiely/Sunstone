"""The trust services against the hand-built fixture: freshness, lineage, definitions and
reference documents. Expected values are read off the fixture by hand."""

import json
from datetime import UTC, datetime

import pytest
from sunstone_fixture_data import COST_LOADED_AT, small_sunstone_data

from sunstone.services.data_trust import (
    check_data_freshness,
    get_metric_definition,
    get_reference_document,
    trace_result,
)
from sunstone.services.everyday_names import NameChoice
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.result_ids import result_id_for

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def test_freshness_shows_each_kind_of_data_and_its_last_load():
    result = check_data_freshness(data=small_sunstone_data(), now=NOW)

    loads = {row.kind: (row.loads, row.last_loaded_at) for row in result.answer.rows}
    assert loads == {
        "cost": (3, COST_LOADED_AT),
        "operations": (2, datetime(2026, 12, 6, 9, 0, tzinfo=UTC)),
    }
    assert result.as_of == COST_LOADED_AT  # the latest load of any kind


def test_freshness_says_which_billing_months_are_final():
    result = check_data_freshness(data=small_sunstone_data(), now=NOW)

    statuses = {
        (row.provider, row.billing_period): row.status for row in result.answer.billing_months
    }
    assert statuses == {
        ("AWS", "2026-10"): "Invoiced",
        ("AWS", "2026-11"): "Awaiting invoice",
        ("Example AI Vendor", "2026-10"): "Invoiced",
        ("Example AI Vendor", "2026-11"): "Awaiting invoice",
    }
    assert any("AWS 2026-11 (awaiting invoice)" in caveat for caveat in result.caveats)


def test_freshness_counts_successes_and_failures_per_provider_step():
    result = check_data_freshness(data=small_sunstone_data(), now=NOW)

    downloads = next(
        row
        for row in result.answer.provider_activity
        if (row.provider, row.event) == ("aws", "file_download")
    )
    assert (downloads.successes, downloads.failures) == (2, 1)
    assert downloads.latest_billing_period == "2026-11"
    assert any("aws file_download (1)" in caveat for caveat in result.caveats)
    assert len(result.next_steps) >= 2


def spend_result_id(data):
    inputs = {
        "period": ["2026-11-01", "2026-12-01"],
        "group_by": "provider",
        "cost_basis": "EffectiveCost",
        "scope": "ai",
    }
    return result_id_for("summarize_spend", inputs, data.snapshot().version), inputs


def test_trace_rebuilds_a_spend_answers_lineage_from_its_id():
    data = small_sunstone_data()
    result_id, inputs = spend_result_id(data)

    lineage = trace_result(result_id, data=data).answer

    assert lineage.service == "summarize_spend"
    assert lineage.inputs == inputs
    assert lineage.data_unchanged_since is True
    assert any("FROM sunstone.v_cost_allocated" in query.sql for query in lineage.rows)
    # Only the newest load of each provider, table and month: two loads of fact_cost become one.
    assert [
        (load.loaded_into, load.loaded_at, load.file_name, load.rows)
        for load in lineage.file_loads
    ] == [("sunstone.fact_cost", COST_LOADED_AT, "focus_2026-11.parquet", 5)]
    assert [(event.provider, event.event, event.events) for event in lineage.upstream_events] == [
        ("aws", "file_download", 2)
    ]
    assert "ai_spend" in [metric.name for metric in lineage.metrics]


def test_trace_says_when_data_has_changed_since_the_answer():
    result_id, _ = spend_result_id(small_sunstone_data())

    result = trace_result(result_id, data=small_sunstone_data(provenance_event_count=7))

    assert result.answer.data_unchanged_since is False
    assert any("call the tool again" in caveat for caveat in result.caveats)


def test_trace_of_a_reference_answer_says_it_read_no_loaded_data():
    definition = get_metric_definition("lift")

    result = trace_result(definition.result_id, data=small_sunstone_data())

    assert result.answer.service == "get_metric_definition"
    assert result.answer.file_loads == []
    assert any("reads no loaded data" in caveat for caveat in result.caveats)


def test_trace_refuses_an_id_that_was_changed():
    data = small_sunstone_data()
    result_id, _ = spend_result_id(data)

    changed = result_id[:-1] + ("1" if result_id[-1] != "1" else "2")

    with pytest.raises(InputNotUnderstoodError):
        trace_result(changed, data=data)


def test_everyday_words_find_a_metric_definition():
    result = get_metric_definition("ROI")

    assert result.answer.name == "savings_minus_total_cost_of_ai"
    assert result.answer.formula
    assert len(result.next_steps) >= 2


def test_words_that_fit_several_metrics_come_back_as_options():
    result = get_metric_definition("spend")

    assert isinstance(result.answer, NameChoice)
    assert len(result.answer.rows) >= 2
    assert all(step.tool == "get_metric_definition" for step in result.next_steps)


def test_an_unknown_metric_is_refused_with_examples():
    with pytest.raises(InputNotUnderstoodError, match="Try one of"):
        get_metric_definition("happiness")


def test_reference_documents_by_uri():
    metrics = json.loads(get_reference_document("sunstone://metrics").answer.text)
    lift = json.loads(get_reference_document("sunstone://metrics/lift").answer.text)
    glossary = get_reference_document("sunstone://glossary").answer
    dictionary = get_reference_document("sunstone://data-dictionary").answer.text

    assert "value_created" in [metric["name"] for metric in metrics]
    assert lift["name"] == "lift"
    assert glossary.mime_type == "text/markdown"
    assert "FOCUS 1.2" in dictionary
    assert "| EffectiveCost | Decimal | Mandatory |" in dictionary
    assert "x_UseCase" in dictionary


def test_an_unknown_document_is_refused_with_the_valid_uris():
    with pytest.raises(InputNotUnderstoodError, match="sunstone://glossary"):
        get_reference_document("sunstone://budget")
