"""Result IDs: deterministic, self-describing, and checked when decoded."""

import pytest

from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.result_ids import decode_result_id, result_id_for

INPUTS = {"period": ["2026-11-01", "2026-12-01"], "group_by": "provider"}


def test_the_same_service_inputs_and_snapshot_give_the_same_id():
    first = result_id_for("summarize_spend", INPUTS, "abc123")
    # The same inputs in another order are the same question.
    second = result_id_for("summarize_spend", dict(reversed(INPUTS.items())), "abc123")

    assert first == second


def test_a_different_snapshot_or_input_gives_a_different_id():
    original = result_id_for("summarize_spend", INPUTS, "abc123")

    assert result_id_for("summarize_spend", INPUTS, "def456") != original
    assert (
        result_id_for("summarize_spend", {**INPUTS, "group_by": "service"}, "abc123") != original
    )


def test_an_id_decodes_to_its_service_inputs_and_snapshot():
    decoded = decode_result_id(result_id_for("get_spend_trend", INPUTS, "abc123"))

    assert decoded.service == "get_spend_trend"
    assert decoded.inputs == INPUTS
    assert decoded.snapshot_version == "abc123"


def test_a_changed_id_is_refused_with_a_reason():
    result_id = result_id_for("summarize_spend", INPUTS, "abc123")
    changed = result_id.replace("summarize_spend", "get_spend_trend")

    with pytest.raises(InputNotUnderstoodError, match="does not match its own check"):
        decode_result_id(changed)


def test_text_that_is_not_an_id_is_refused_with_an_example():
    with pytest.raises(InputNotUnderstoodError, match="such as summarize_spend~"):
        decode_result_id("the number from before")
