"""The fictional order form and its Amendment 1, with their facts as a person would approve them."""

from __future__ import annotations

import json
from typing import Any

from sunstone.config import REPO_ROOT

CASE = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"
ORDER_FORM = CASE / "order_form.md"
REVIEWED_ANSWER = CASE / "expected_extraction.json"
AMENDMENT = (
    REPO_ROOT / "docs" / "examples" / "contract_packet_example_ai_vendor" / "amendment_1.md"
)
LARGE_MODEL_OUTPUT = "Model API - Large model, output tokens"
AMENDMENT_QUOTE = {
    "document_file": AMENDMENT.name,
    "page": 1,
    "quote": "From October 1, 2026, the Large model output token rate in Section 3 of the Order "
    "Form is replaced with $12.00 per 1M tokens.",
}


def order_form_facts() -> dict[str, Any]:
    """The order form's facts: 8 prices, with no dates of their own. A new copy each time."""
    facts = json.loads(REVIEWED_ANSWER.read_text(encoding="utf-8"))
    for price in facts["price_terms"]:
        price.setdefault("first_day", None)
        price.setdefault("last_day", None)
    return facts


def amended_facts(
    old_price_last_day: str | None = "2026-09-30",
    new_price_first_day: str | None = "2026-10-01",
) -> dict[str, Any]:
    """The facts once the amendment is read too: a ninth price, last in the list."""
    facts = order_form_facts()
    old_price = next(
        price
        for price in facts["price_terms"]
        if price["service_name"] == LARGE_MODEL_OUTPUT and price["price_type"] == "contracted"
    )
    new_price = old_price | {
        "evidence": [dict(AMENDMENT_QUOTE)],
        "amount": "12.00",
        "first_day": new_price_first_day,
    }
    old_price["evidence"].append(dict(AMENDMENT_QUOTE))
    old_price["last_day"] = old_price_last_day
    facts["price_terms"].append(new_price)
    return facts
