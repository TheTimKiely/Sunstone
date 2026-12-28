"""The response envelope every service returns, as Pydantic models.

Every answer, whichever adapter shows it, says what it is (unit, period, cost basis or evidence
grade), how current its data is (as_of), what it assumes, where it is weak (caveats), and what
to ask next (next_steps). result_id lets trace_result rebuild its lineage on demand.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from sunstone.local_time import LocalDatetime, local_text
from sunstone.logging_setup import current_request_id

# An amount of money as exact decimal text, such as "1234.5678": never rounded and never a
# floating-point number, so an assistant can repeat it exactly.
DecimalText = Annotated[
    str,
    Field(description="An exact decimal amount as text, such as 1234.5678. Never rounded."),
]


def decimal_text(amount: Decimal | None) -> str | None:
    """An exact Decimal as fixed-point text (no exponent), or None when it is missing."""
    if amount is None:
        return None
    return format(amount, "f")


class CostBasis(StrEnum):
    """The FOCUS cost column a spend figure sums. Each answers a different question."""

    LIST_COST = "ListCost"  # the public price, before any discount
    CONTRACTED_COST = "ContractedCost"  # the negotiated price, before commitment discounts
    BILLED_COST = "BilledCost"  # what the invoice shows
    EFFECTIVE_COST = "EffectiveCost"  # after discounts, with commitments spread over their term


class EvidenceGrade(StrEnum):
    """How strongly a value figure is proven, strongest first."""

    MEASURED = "measured"  # AI-supported work against the comparison group, same period
    ESTIMATED = "estimated"  # against the baseline before AI only, or modeled from inputs
    ASSUMED = "assumed"  # a stated assumption with no measurement yet


EVIDENCE_GRADES_STRONGEST_FIRST = (
    EvidenceGrade.MEASURED,
    EvidenceGrade.ESTIMATED,
    EvidenceGrade.ASSUMED,
)


def weakest_evidence_grade(grades: list[EvidenceGrade]) -> EvidenceGrade | None:
    """The weakest of the grades, which is how strong a result made of them is."""
    if not grades:
        return None
    return max(grades, key=EVIDENCE_GRADES_STRONGEST_FIRST.index)


class ValueStatus(StrEnum):
    """Whether a value figure has been observed or is a forecast. Never add the two."""

    REALIZED = "realized"  # observed in the data
    PROJECTED = "projected"  # a forecast, such as a year of a renewed customer's margin


class Period(BaseModel):
    """The dates an answer covers: start included, end excluded. Charges count by the UTC day
    they are billed for."""

    model_config = ConfigDict(frozen=True)

    start: date = Field(description="The first day covered.")
    end: date = Field(description="The first day after the period: not covered.")
    label: str = Field(description="The period in words, such as 'November 2026'.")


class Assumption(BaseModel):
    """One assumption behind an answer, in plain words, with its value."""

    statement: str
    value: str


class NextStep(BaseModel):
    """A follow-up question, with the tool and inputs that would answer it."""

    question: str
    tool: str
    inputs: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


AnswerT = TypeVar("AnswerT")


def source_line(
    tool: str,
    result_id: str,
    *,
    period: Period | None = None,
    as_of: datetime | None = None,
    cost_basis: CostBasis | None = None,
    evidence_grade: EvidenceGrade | None = None,
    value_status: ValueStatus | None = None,
) -> str:
    """The answer's source in one line: the tool and result ID, then whichever of the period,
    cost basis, evidence and data time the answer has. as_of is shown in local time.

    Inside an MCP call the line ends with the call's request ID, so an answer read in a chat
    leads straight to the call's lines in the server log (`sunstone mcp calls <id>`). The
    result ID stays deterministic; only this line differs between two identical calls."""
    parts = [f"Source: Sunstone {tool}, result {result_id}"]
    if period is not None:
        parts.append(period.label)
    if cost_basis is not None:
        parts.append(f"cost basis {cost_basis.value}")
    if evidence_grade is not None:
        evidence = f"evidence {evidence_grade.value}"
        if value_status is not None:
            evidence += f", {value_status.value}"
        parts.append(evidence)
    if as_of is not None:
        parts.append(f"data as of {local_text(as_of)}")
    request_id = current_request_id()
    if request_id is not None:
        parts.append(f"request {request_id}")
    return "; ".join(parts) + "."


class SunstoneResult(BaseModel, Generic[AnswerT]):  # noqa: UP046 - Python 3.11 has no `class X[T]`
    """The envelope around every answer. answer holds the figures or rows."""

    result_id: str = Field(
        description="Pass it to trace_result to see the sources, queries and formulas behind "
        "this answer."
    )
    source: str = Field(
        description="Where the answer came from, in one line: copy it after every figure "
        "taken from this answer."
    )
    answer: AnswerT
    unit: str = Field(description="The unit of the figures, such as USD, hours or percent.")
    period: Period | None = Field(description="The dates covered, or none for reference data.")
    as_of: LocalDatetime | None = Field(
        description="When the data behind the answer was last loaded, in local time."
    )
    cost_basis: CostBasis | None = Field(
        default=None, description="Spend answers only: the FOCUS cost column summed."
    )
    evidence_grade: EvidenceGrade | None = Field(
        default=None,
        description="Value answers only: how strongly the value is proven. When figures "
        "differ, each has its own grade and this is the weakest.",
    )
    value_status: ValueStatus | None = Field(
        default=None,
        description="Value answers only: realized (observed) or projected (forecast) for the "
        "headline figures. Realized and projected value are never added together.",
    )
    assumptions: list[Assumption] = Field(default_factory=list)
    caveats: list[str] = Field(
        default_factory=list,
        description="Small samples, missing data, provisional billing months, unallocated spend.",
    )
    next_steps: list[NextStep] = Field(
        default_factory=list, description="Two or three follow-up questions to offer the user."
    )
