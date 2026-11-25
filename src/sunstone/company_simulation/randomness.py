"""Reproducible randomness: one random stream per week and per source system.

Each week's data for each source (support, sales, the bill, ...) draws from its own stream,
derived from the company seed, the ISO week and the source's name with NumPy's SeedSequence.
So:
- running the same week again gives exactly the same data;
- adding a week never changes the weeks before it, because no week's stream depends on
  another's;
- changing how one source is simulated does not shift the random numbers of the others.
"""

from __future__ import annotations

import zlib

import numpy as np

from sunstone.company_simulation.calendar import Week


def random_stream(company_seed: int, week: Week, source_name: str) -> np.random.Generator:
    """The random stream for one source system in one week."""
    iso = week.start.isocalendar()
    # crc32 turns the name into a number that is the same on every machine and Python run,
    # unlike hash(), which changes between runs.
    seed_sequence = np.random.SeedSequence(
        entropy=company_seed,
        spawn_key=(int(iso.year), int(iso.week), zlib.crc32(source_name.encode("utf-8"))),
    )
    return np.random.default_rng(seed_sequence)


def company_stream(company_seed: int, purpose: str) -> np.random.Generator:
    """A random stream for something drawn once for the whole company, such as the use cases'
    value drivers or the customers it already has when the simulation starts."""
    seed_sequence = np.random.SeedSequence(
        entropy=company_seed, spawn_key=(zlib.crc32(purpose.encode("utf-8")),)
    )
    return np.random.default_rng(seed_sequence)
