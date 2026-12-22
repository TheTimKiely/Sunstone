"""The prices of a contract with the days each one covers, in the form a bill can be checked against.

A contract states a price's dates only when they differ from the contract's own, as an amendment
does. Here every price gets both ends, so a charge's day finds its price. Nothing is rounded or
converted.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations

from sunstone.contract_extraction import comparable
from sunstone.contract_fact_rules import BrokenRule
from sunstone.contract_ontology import ContractExtraction, PriceType

RULE_ONE_PRICE_A_DAY = "A service can't have two contracted prices on the same day."
RULE_PRICE_WITHIN_CONTRACT = (
    "A price must start before the contract ends, and end after it starts."
)


@dataclass(frozen=True)
class DatedPrice:
    """One price, and the UTC days it covers: effective_from is included and effective_to is not.
    None: the contract does not say."""

    position: int  # its place in the facts' price_terms, which leads back to its quotes
    service_name: str
    price_type: str
    price_basis: str
    amount: Decimal
    billing_currency: str
    pricing_unit: str
    quantity: Decimal | None
    effective_from: date | None
    effective_to: date | None


def dated_prices(facts: ContractExtraction) -> list[DatedPrice]:
    """Every price in the facts. A price with no first or last day of its own takes the contract
    period's."""
    period = facts.contract_period
    prices = []
    for position, price in enumerate(facts.price_terms):
        first_day = price.first_day or (period.first_day if period else None)
        last_day = price.last_day or (period.last_day if period else None)
        prices.append(
            DatedPrice(
                position=position,
                service_name=price.service_name,
                price_type=price.price_type.value,
                price_basis=price.price_basis.value,
                amount=price.amount,
                billing_currency=price.billing_currency,
                pricing_unit=price.pricing_unit,
                quantity=price.quantity,
                effective_from=first_day,
                effective_to=last_day + timedelta(days=1) if last_day else None,
            )
        )
    return prices


def line_key(service_name: str) -> str:
    """What makes two service names the same contract line: capitals and spacing don't matter."""
    return comparable(service_name).casefold()


def price_date_problems(
    prices: Sequence[DatedPrice], lines: Mapping[int, Hashable] | None = None
) -> list[BrokenRule]:
    """Prices that cover no day, and contracted prices of one line that share a day.

    lines gives each price's contract line, by the price's position. Without it, prices with the
    same service name are one line.
    """
    problems = [
        BrokenRule(
            _place(price),
            RULE_PRICE_WITHIN_CONTRACT,
            f"It would start on {day_in_words(price.effective_from)} and end on "
            f"{day_in_words(price.effective_to - timedelta(days=1))}.",
        )
        for price in prices
        if _covers_no_day(price)
    ]
    by_line: dict[Hashable, list[DatedPrice]] = defaultdict(list)
    for price in prices:
        if price.price_type == PriceType.CONTRACTED.value and not _covers_no_day(price):
            line = lines[price.position] if lines else line_key(price.service_name)
            by_line[line].append(price)
    for prices_of_line in by_line.values():
        for one, other in combinations(prices_of_line, 2):
            start = max(one.effective_from or date.min, other.effective_from or date.min)
            end = min(one.effective_to or date.max, other.effective_to or date.max)
            if start < end:
                problems.append(
                    BrokenRule(
                        _place(other),
                        RULE_ONE_PRICE_A_DAY,
                        f"{_amount(one)} and {_amount(other)} would both apply "
                        f"{_days_between(start, end)}. Enter the last day of the old price or the "
                        "first day of the new one. If they are for different things, give them "
                        "different names.",
                    )
                )
    return problems


def _covers_no_day(price: DatedPrice) -> bool:
    return bool(
        price.effective_from and price.effective_to and price.effective_from >= price.effective_to
    )


def _place(price: DatedPrice) -> str:
    return f'Price "{price.service_name}" ({price.price_type})'


def _amount(price: DatedPrice) -> str:
    return f"{price.amount} {price.billing_currency}"


def _days_between(start: date, end: date) -> str:
    """In words. The end is the day after the last one; date.min and date.max stand for unknown."""
    if start == date.min and end == date.max:
        return "on every day"
    if start == date.min:
        return f"until {day_in_words(end - timedelta(days=1))}"
    if end == date.max:
        return f"from {day_in_words(start)}"
    return f"from {day_in_words(start)} to {day_in_words(end - timedelta(days=1))}"


def day_in_words(day: date) -> str:
    """Such as 30 April 2027."""
    return f"{day.day} {day:%B %Y}"
