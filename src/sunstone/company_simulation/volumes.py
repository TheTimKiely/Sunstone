"""How many events a week has: base rate, trend, calendar, momentum and noise.

    expected count = base weekly rate x trend x calendar factor x exp(momentum)
    count          = drawn around the expected count, with more spread than a Poisson count

Momentum is a first-order autoregressive term on the log of the volume: this week's momentum is
persistence x last week's plus a small random shock. A busy week therefore tends to follow a
busy week, as in real work queues, instead of each week being independent.

The spread comes from a gamma-Poisson (negative binomial) draw: real weekly counts vary more
than a Poisson count with the same mean would. The parameters are in parameters.toml.
"""

from __future__ import annotations

import numpy as np

from sunstone.company_simulation.parameters import WeeklyVolume


def next_momentum(rng: np.random.Generator, momentum: float, volume: WeeklyVolume) -> float:
    """This week's momentum, from last week's."""
    return volume.momentum_persistence * momentum + float(rng.normal(0.0, volume.momentum_spread))


def expected_weekly_count(
    base_weekly_rate: float, trend: float, calendar_factor: float, momentum: float
) -> float:
    return base_weekly_rate * trend * calendar_factor * float(np.exp(momentum))


def draw_weekly_count(
    rng: np.random.Generator, expected_count: float, volume: WeeklyVolume
) -> int:
    """A count around the expected count, over-dispersed: variance = mean + mean^2 / dispersion."""
    if expected_count <= 0:
        return 0
    rate = rng.gamma(shape=volume.dispersion, scale=expected_count / volume.dispersion)
    return int(rng.poisson(rate))
