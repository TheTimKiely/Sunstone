"""What an evaluation's model calls cost: tokens times the price table in config.toml.

These are calculated costs (evidence class CALCULATED), never billed ones. A model on the local
network has no API cost; what its hardware and power cost is not counted.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from sunstone.config import ModelTokenPrice
from sunstone.structured_answers import MAXIMUM_ATTEMPTS, TokenCounts

ONE_MILLION = Decimal(1_000_000)


class ModelCosts:
    """One model's token prices. prices is None for a model with no API charge."""

    def __init__(self, model: str, prices: Sequence[ModelTokenPrice] | None) -> None:
        self.model = model
        self.is_free = prices is None
        # Shortest limit first, and the price with no limit last.
        self.prices = sorted(
            (price for price in prices or () if price.model == model),
            key=lambda price: (
                price.maximum_prompt_tokens is None,
                price.maximum_prompt_tokens or 0,
            ),
        )
        if not self.is_free and not self.prices:
            raise ValueError(
                f"There is no price for {model}: add a [[contract_evaluation.prices]] entry to "
                "config.toml."
            )

    def price_for_prompt(self, prompt_tokens: int) -> ModelTokenPrice:
        return next(
            price
            for price in self.prices
            if price.maximum_prompt_tokens is None or prompt_tokens <= price.maximum_prompt_tokens
        )

    def cost_of(self, tokens: TokenCounts) -> Decimal | None:
        """One call's cost in USD, unrounded, or None when a token count was not reported."""
        if self.is_free:
            return Decimal(0)
        if None in (tokens.input, tokens.cache_write, tokens.cache_read, tokens.output):
            return None
        price = self.price_for_prompt(tokens.input + tokens.cache_write + tokens.cache_read)
        return (
            tokens.input * price.input_usd_per_million
            + tokens.cache_write * price.cache_write_usd_per_million
            + tokens.cache_read * price.cache_read_usd_per_million
            + tokens.output * price.output_usd_per_million
        ) / ONE_MILLION

    def cost_with_every_attempt(self, prompt_tokens: int, answer_tokens: int) -> Decimal:
        """The cost of one extraction that uses every attempt, given the first prompt's and
        each answer's size. Each correction sends the earlier answers back, with problems taken
        to be as long as the answer. All input is priced as a cache write, the dearest kind."""
        total = Decimal(0)
        for earlier_answers in range(MAXIMUM_ATTEMPTS):
            input_tokens = prompt_tokens + 2 * earlier_answers * answer_tokens
            total += self.cost_of(
                TokenCounts(input=0, cache_write=input_tokens, cache_read=0, output=answer_tokens)
            )
        return total
