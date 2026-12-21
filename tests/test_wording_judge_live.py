"""Ask a real judge model about wordings whose meaning is known, to see whether a change to the
judge's instructions, or another judge model, makes it worse.

Needs a judge model on an Ollama server, so it is skipped unless SUNSTONE_TEST_JUDGE_URL is set,
such as http://localhost:11434. SUNSTONE_TEST_JUDGE_MODEL names the model (default qwen3.5:9b).
It takes about a minute and has no API cost.

The wordings are ones two models wrote for the sample case, CASE-001, and invented ones that
must be refused. Their labels are not a reviewed answer, and nothing here is used to score a
model:

- "amount": a price name a model wrote on a price whose amount only one reviewed price has, so
  the right name does not rest on anyone's reading;
- "developer": the developer's own reading of a billing name;
- "invented": made up to be something the reviewed answer does not list.

Wordings a careful reader could take either way are left out. The check passes when the judge
matches no wording to the wrong reviewed wording, and refuses at most two that are right: in the
first trial of this judge it refused one of them in one of its two list orders.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("pydantic")

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_evaluation.scoring import WordingQuestion  # noqa: E402
from sunstone.contract_evaluation.wording_judge import WordingJudge  # noqa: E402
from sunstone.contract_extraction import (  # noqa: E402
    contract_packet_message,
    read_contract_packet,
)
from sunstone.ollama_client import OllamaAnswerClient  # noqa: E402

JUDGE_URL = os.getenv("SUNSTONE_TEST_JUDGE_URL")
pytestmark = pytest.mark.skipif(
    not JUDGE_URL, reason="Requires a judge model on an Ollama server (SUNSTONE_TEST_JUDGE_URL)"
)

ORDER_FORM = (
    REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing" / "order_form.md"
)
SERVICE_NAMES = (
    "AI Assistant Seats - Standard",
    "AI Assistant Seats - Developer",
    "Model API - Large model, input tokens",
    "Model API - Large model, output tokens",
    "Model API - Small model, input tokens",
    "Model API - Small model, output tokens",
)
LARGE_IN, LARGE_OUT, SMALL_IN, SMALL_OUT = SERVICE_NAMES[2:]
BILLING_NAMES = ("Subscription Fees (AI Assistant Seats)", "Usage Fees (Model API)")
SUBSCRIPTION, USAGE = BILLING_NAMES
REVIEWED = {"service_name": SERVICE_NAMES, "applies_to": BILLING_NAMES}

# (field, the wording to check, the reviewed wording it means or None, where the label is from)
WORDINGS: list[tuple[str, str, str | None, str]] = [
    ("service_name", "Large model input tokens", LARGE_IN, "amount"),
    ("service_name", "Large model output tokens", LARGE_OUT, "amount"),
    ("service_name", "Small model input tokens", SMALL_IN, "amount"),
    ("service_name", "Small model output tokens", SMALL_OUT, "amount"),
    ("service_name", "Model API, large model, input tokens", LARGE_IN, "amount"),
    ("service_name", "Model API, large model, output tokens", LARGE_OUT, "amount"),
    ("service_name", "Model API, small model, input tokens", SMALL_IN, "amount"),
    ("service_name", "Model API, small model, output tokens", SMALL_OUT, "amount"),
    ("service_name", "Model API, Large model, input tokens", LARGE_IN, "amount"),
    ("service_name", "Model API, Large model, output tokens", LARGE_OUT, "amount"),
    ("service_name", "Model API, Small model, input tokens", SMALL_IN, "amount"),
    ("service_name", "Model API, Small model, output tokens", SMALL_OUT, "amount"),
    ("applies_to", "AI Assistant Seats (Subscription Fees)", SUBSCRIPTION, "developer"),
    ("applies_to", "Model API usage fees", USAGE, "developer"),
    ("applies_to", "Subscription Fees", SUBSCRIPTION, "developer"),
    ("service_name", "Model API usage fees (minimum commitment)", None, "developer"),
    ("applies_to", "all fees", None, "developer"),
    ("service_name", "Model API - Medium model, input tokens", None, "invented"),
    ("service_name", "Model API, large model, cached input tokens", None, "invented"),
    ("service_name", "AI Assistant Seats - Enterprise", None, "invented"),
    ("service_name", "Onboarding services", None, "invented"),
    ("applies_to", "Support fees", None, "invented"),
]


def test_the_judge_matches_no_wording_wrongly_and_refuses_few_that_are_right():
    client = OllamaAnswerClient(
        JUDGE_URL,
        os.getenv("SUNSTONE_TEST_JUDGE_MODEL", "qwen3.5:9b"),
        context_tokens=32768,
        thinking=False,
        temperature=0,
    )
    judge = WordingJudge(client)
    packet_text = contract_packet_message(read_contract_packet([ORDER_FORM]))

    wrongly_matched, wrongly_refused, answers_differed = [], [], []
    for field, wording, expected, label_from in WORDINGS:
        decision = judge.decide(packet_text, WordingQuestion(field, wording, REVIEWED[field]))
        about = f"{wording!r} ({label_from}): {[answer.reason for answer in decision.answers]}"
        if decision.answers_differed:
            answers_differed.append(about)
        if decision.same_as is not None and decision.same_as != expected:
            wrongly_matched.append(
                f"matched to {decision.same_as!r}, expected {expected!r}: {about}"
            )
        elif decision.same_as is None and expected is not None:
            wrongly_refused.append(about)

    print(f"\nAnswers that differed between the two orders: {answers_differed}")
    print(f"Right wordings refused: {wrongly_refused}")
    assert wrongly_matched == []
    assert len(wrongly_refused) <= 2, wrongly_refused
