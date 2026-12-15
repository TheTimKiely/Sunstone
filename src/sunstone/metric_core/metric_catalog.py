"""The metric catalog: every metric's meaning, formula, unit, owner and version.

The entries live in metric_catalog.toml beside this module, which is the single source of
truth. This module reads the file and validates each entry into a MetricDefinition when it
loads, so a malformed catalog fails at once rather than when a user asks for a metric.
"""

from __future__ import annotations

import functools
import logging
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sunstone.metric_core.results import EvidenceGrade, ValueStatus

logger = logging.getLogger(__name__)

METRIC_CATALOG_PATH = Path(__file__).resolve().parent / "metric_catalog.toml"


class MetricDefinition(BaseModel):
    """One metric, as the catalog defines it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(description="The metric's catalog name, such as value_created.")
    title: str
    plain_meaning: str = Field(description="What the metric means, in plain words.")
    formula: str
    unit: str
    owner: str
    version: int = Field(ge=1)
    cost_basis: str | None = Field(
        default=None, description="Spend metrics: the FOCUS cost column, or 'chosen'."
    )
    evidence_grade: EvidenceGrade | None = None
    value_status: ValueStatus | None = None
    code: str | None = Field(default=None, description="Where the formula is implemented.")
    aliases: tuple[str, ...] = Field(
        default=(), description="Everyday words a user might use for this metric."
    )


class MetricCatalog(BaseModel):
    """Every metric in the catalog, by name."""

    model_config = ConfigDict(frozen=True)

    metrics: dict[str, MetricDefinition]

    def get(self, name: str) -> MetricDefinition:
        """The metric with exactly this catalog name. KeyError if there is none."""
        return self.metrics[name]


def read_metric_catalog(path: Path = METRIC_CATALOG_PATH) -> MetricCatalog:
    """Read and validate the catalog file. ValueError names the entry that is wrong."""
    text = path.read_text(encoding="utf-8")
    raw = tomllib.loads(text)
    entries = raw.get("metrics")
    if not isinstance(entries, dict) or not entries:
        raise ValueError(f"The metric catalog {path} has no [metrics.<name>] entries")
    metrics = {}
    for name, fields in entries.items():
        try:
            metrics[name] = MetricDefinition(name=name, **fields)
        except ValidationError as err:
            raise ValueError(f"Metric {name!r} in {path} is not valid: {err}") from err
    logger.info(
        "Read the metric catalog from %s: %d metrics (%d bytes).",
        path,
        len(metrics),
        len(text.encode("utf-8")),
    )
    return MetricCatalog(metrics=metrics)


@functools.cache
def metric_catalog() -> MetricCatalog:
    """The catalog, read once per process."""
    return read_metric_catalog()
