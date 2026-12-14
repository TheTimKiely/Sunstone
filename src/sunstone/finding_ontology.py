"""The ontology of a finding: what an AI-written answer from Sunstone's data must contain, and
the rules it must obey.

An ontology names the kinds of things in a domain, their properties, the values those
properties may take, how the things relate, and the rules they obey. Here:

- the kinds of things are Pydantic models: Finding, which holds Figures and Comparisons;
- the allowed values are enums: CostType, EvidenceClass, GroupAssignment, Confidence;
- the rules are validators, such as "an effect can be claimed only when the groups were
  assigned at random".

The models become a JSON Schema that is sent with each request, so the Claude API can only
answer in this shape (structured outputs). The validators then check the rules a schema
cannot express. finding_client.py sends any broken rule back to the model to fix.
"""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from sunstone.answer_rules import MINIMUM_RECORDS_FOR_A_COMPARISON
from sunstone.structured_answers import CaseInsensitiveEnum

CURRENCY_CODE_PATTERN = re.compile(r"[A-Z]{3}")  # ISO 4217, such as USD


class CostType(CaseInsensitiveEnum):
    """Which cost a money figure is. Sunstone never labels a number just "cost"."""

    BILLED_COST = "billed_cost"  # FOCUS BilledCost: on the invoice, after credits
    EFFECTIVE_COST = "effective_cost"  # FOCUS EffectiveCost: commitments spread over time
    LIST_COST = "list_cost"  # FOCUS ListCost: the public on-demand price
    CONTRACTED_COST = "contracted_cost"  # FOCUS ContractedCost: at negotiated rates
    # What an AI tool's requests cost (fact_ai_usage.usage_cost): not a FOCUS cloud charge.
    AI_TOOL_USAGE_COST = "ai_tool_usage_cost"


class EvidenceClass(CaseInsensitiveEnum):
    """How a figure was arrived at, using Sunstone's evidence classes."""

    OBSERVED = "observed"  # a value that appears in the query results
    CALCULATED = "calculated"  # worked out from observed values, such as a sum or a share
    MODELED = "modeled"  # an estimate, such as a saving if something changed


class GroupAssignment(CaseInsensitiveEnum):
    """How the groups in a comparison were formed: only random assignment shows a cause."""

    RANDOM = "random"  # such as fact_task's holdout group
    NOT_RANDOM = "not_random"


class Confidence(CaseInsensitiveEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Figure(BaseModel):
    """One number in a finding, with where it came from and what kind of number it is."""

    label: str = Field(description="What the number is, in plain words.")
    value: Decimal = Field(description="The number, exactly as in the query results if observed.")
    unit: str = Field(
        description="A currency code such as USD for money; otherwise the unit, such as "
        "tokens, tasks or percent."
    )
    cost_type: CostType | None = Field(
        default=None, description="Which cost the figure is. Required for money; empty otherwise."
    )
    record_count: int = Field(ge=0, description="How many records stand behind the figure.")
    evidence: EvidenceClass
    query_name: str = Field(description="The name of the query in the request it comes from.")
    calculation: str | None = Field(
        default=None, description="For a calculated figure: how it was worked out."
    )
    assumptions: list[str] = Field(
        default_factory=list, description="For a modeled figure: what was assumed."
    )

    @model_validator(mode="after")
    def follows_the_figure_rules(self) -> Figure:
        is_money = CURRENCY_CODE_PATTERN.fullmatch(self.unit) is not None
        if is_money and self.cost_type is None:
            raise ValueError(
                f"{self.label!r} is money ({self.unit}), so it must say which cost type it is"
            )
        if self.cost_type is not None and not is_money:
            raise ValueError(
                f"{self.label!r} has a cost type, so its unit must be a currency code, "
                f"not {self.unit!r}"
            )
        if self.evidence is EvidenceClass.CALCULATED and not self.calculation:
            raise ValueError(f"{self.label!r} is calculated, so it must say how")
        if self.evidence is EvidenceClass.MODELED and not self.assumptions:
            raise ValueError(f"{self.label!r} is modeled, so it must list its assumptions")
        return self


class Comparison(BaseModel):
    """Two groups compared on one measure, and what the comparison can and cannot show."""

    measure: str = Field(description="What is compared, such as rework rate.")
    query_name: str = Field(description="The name of the query in the request it comes from.")
    first_group: str
    first_group_records: int = Field(ge=0)
    second_group: str
    second_group_records: int = Field(ge=0)
    assignment: GroupAssignment
    claims_an_effect: bool = Field(
        description="True: one thing caused the difference. False: the groups only differ."
    )
    is_conclusive: bool
    conclusion: str

    @model_validator(mode="after")
    def claims_only_what_the_groups_support(self) -> Comparison:
        if self.claims_an_effect and self.assignment is not GroupAssignment.RANDOM:
            raise ValueError(
                f"Comparison of {self.measure!r} claims an effect, but its groups were not "
                "assigned at random: call it a difference"
            )
        smallest_group = min(self.first_group_records, self.second_group_records)
        if self.is_conclusive and smallest_group < MINIMUM_RECORDS_FOR_A_COMPARISON:
            raise ValueError(
                f"Comparison of {self.measure!r} has a group of {smallest_group} records, under "
                f"{MINIMUM_RECORDS_FOR_A_COMPARISON}: call it too few to tell"
            )
        return self


class Finding(BaseModel):
    """An answer to one question from Sunstone's data, with its work shown."""

    question: str
    data_can_answer: bool = Field(
        description="Whether the data can answer the question, after reading the notes on "
        "the tables the queries read."
    )
    why_or_why_not: str
    answer: str = Field(description="The answer in plain English for a senior reader.")
    figures: list[Figure]
    comparisons: list[Comparison] = Field(default_factory=list)
    rows_left_out: str = Field(description="Rows removed by filters or joins, how many, and why.")
    confidence: Confidence
    what_would_settle_it: str = Field(
        description="What data or test would settle the question, if it is open."
    )

    @model_validator(mode="after")
    def concludes_only_what_the_data_can_answer(self) -> Finding:
        if not self.data_can_answer:
            overreaching = [
                comparison.measure
                for comparison in self.comparisons
                if comparison.is_conclusive or comparison.claims_an_effect
            ]
            if overreaching:
                raise ValueError(
                    "The finding says the data cannot answer the question, yet calls these "
                    f"comparisons conclusive or causal: {', '.join(overreaching)}"
                )
        return self
