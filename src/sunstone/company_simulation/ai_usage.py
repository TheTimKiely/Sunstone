"""AI requests: one row per request a task made to the AI vendor's models.

How many requests: the usable requests a task needs, plus regenerations of unusable output.
How many tokens: drawn around the use case's typical count, scaled so the use case's AI cost per
unit is its drawn share of the labor AI saves (ai_effects.token_scale). Tokens are heavy-tailed
(parameters.toml, [ai_usage]): a wide spread, and a few long-context requests several times
longer, with the average kept at the typical count.
When: while the work is being done, between the task's start and the end of its hands-on time.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import UseCaseDrivers, token_scale
from sunstone.company_simulation.company import (
    AI_USAGE_BY_DIVISION,
    LARGE_MODEL,
    MICRO_USD_PER_USD,
    SMALL_MODEL,
    TOKEN_PRICE_MICRO_USD,
)
from sunstone.company_simulation.context import WeekContext, parse_time, time_text
from sunstone.company_simulation.use_cases import USE_CASE_BY_ID

OUTPUT_TOKEN_SPREAD = 0.5  # answers vary less than prompts, which may include whole documents
MINIMUM_INPUT_TOKENS = 10
MINIMUM_OUTPUT_TOKENS = 5
MINIMUM_WORKING_MINUTES = 5
# No request is longer than this many typical requests: a model's context window bounds how
# much one request can carry. It trims the far tail and moves the average by under 2 percent.
MAXIMUM_TOKENS_AS_MULTIPLE_OF_TYPICAL = 25


def create_requests(
    context: WeekContext,
    rng: np.random.Generator,
    task: dict[str, Any],
    drivers: UseCaseDrivers,
) -> list[dict[str, Any]]:
    """The AI requests one task made, each held until the week it was made in."""
    usage = AI_USAGE_BY_DIVISION[task["division_id"]]
    tail = context.parameters.ai_usage
    scale = token_scale(task["task_type"], task["division_id"], drivers)
    requests_with_regeneration = settings.USABLE_REQUESTS_PER_TASK / drivers.usable_output_share
    request_count = 1 + int(rng.poisson(max(requests_with_regeneration - 1, 0.0)))

    # Keep the average input tokens at the typical count despite the long-context requests and
    # the lognormal spread: E[lognormal] = exp(mu + spread^2 / 2).
    long_context_mean = 1 + tail.long_context_share * (tail.long_context_multiplier - 1)
    input_mu = (
        np.log(usage.input_tokens_mean * scale / long_context_mean) - tail.token_spread**2 / 2
    )
    output_mu = np.log(usage.output_tokens_mean * scale) - OUTPUT_TOKEN_SPREAD**2 / 2

    started = parse_time(task["created_at"])
    working_minutes = max(MINIMUM_WORKING_MINUTES, int(task["hands_on_hours"] * 60))
    requests = []
    for _ in range(request_count):
        model_name = LARGE_MODEL if rng.random() < usage.large_model_share else SMALL_MODEL
        input_tokens = float(rng.lognormal(input_mu, tail.token_spread))
        if rng.random() < tail.long_context_share:
            input_tokens *= tail.long_context_multiplier
        input_tokens = min(
            input_tokens,
            usage.input_tokens_mean * scale * MAXIMUM_TOKENS_AS_MULTIPLE_OF_TYPICAL,
        )
        input_tokens = max(MINIMUM_INPUT_TOKENS, int(input_tokens))
        output_tokens = max(
            MINIMUM_OUTPUT_TOKENS, int(rng.lognormal(output_mu, OUTPUT_TOKEN_SPREAD))
        )
        price = TOKEN_PRICE_MICRO_USD[model_name]
        input_cost = round(input_tokens * price["input"])
        output_cost = round(output_tokens * price["output"])
        made_at = started + pd.Timedelta(minutes=int(rng.integers(0, working_minutes)))
        request = {
            "usage_event_id": f"USE-{context.state.take_id('usage_event'):07d}",
            "task_id": task["task_id"],
            "employee_id": task["employee_id"],
            "event_timestamp": time_text(made_at),
            "ai_tool_name": USE_CASE_BY_ID[task["use_case_id"]].ai_tool,
            "model_name": model_name,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            # Exact costs in millionths of a dollar, for the bill's daily input and output lines.
            "input_cost_micro_usd": input_cost,
            "output_cost_micro_usd": output_cost,
            "usage_cost_usd": (input_cost + output_cost) / MICRO_USD_PER_USD,
        }
        context.write_when("ai_usage_events", made_at, request)
        requests.append(request)
    return requests
