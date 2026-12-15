"""Sunstone's reference documents, by URI: the metric catalog, the glossary and the data
dictionary.

An adapter serves each as an MCP resource; get_reference_document returns the same text for
chat apps that only use tools. Both read this module, so the two can never differ.
"""

from __future__ import annotations

import json
import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path

from sunstone.config import REPO_ROOT
from sunstone.metric_core.metric_catalog import MetricDefinition, metric_catalog
from sunstone.services.input_errors import InputNotUnderstoodError

logger = logging.getLogger(__name__)

METRICS_URI = "sunstone://metrics"
METRIC_URI_PREFIX = "sunstone://metrics/"
METRIC_URI_TEMPLATE = METRIC_URI_PREFIX + "{name}"
GLOSSARY_URI = "sunstone://glossary"
DATA_DICTIONARY_URI = "sunstone://data-dictionary"

GLOSSARY_PATH = REPO_ROOT / "docs" / "glossary.md"
DATA_DICTIONARY_PATH = Path(__file__).resolve().parents[1] / "config" / "data_dictionary.toml"
FOCUS_CATALOG_PATH = Path(__file__).resolve().parents[1] / "schemas" / "focus_catalog.json"

JSON = "application/json"
MARKDOWN = "text/markdown"


@dataclass(frozen=True)
class ReferenceDocument:
    uri: str
    mime_type: str
    text: str


def metric_as_json(metric: MetricDefinition) -> str:
    return json.dumps(metric.model_dump(mode="json"), indent=1)


def metrics_document() -> ReferenceDocument:
    catalog = metric_catalog()
    return ReferenceDocument(
        uri=METRICS_URI,
        mime_type=JSON,
        text=json.dumps(
            [metric.model_dump(mode="json") for metric in catalog.metrics.values()], indent=1
        ),
    )


def metric_document(name: str) -> ReferenceDocument:
    """One metric by its exact catalog name. InputNotUnderstoodError lists the names if unknown."""
    catalog = metric_catalog()
    if name not in catalog.metrics:
        raise InputNotUnderstoodError(
            f"The metric catalog has no metric named {name!r}. Names include "
            f"{', '.join(list(catalog.metrics)[:6])}; read {METRICS_URI} for all of them, or "
            "call get_metric_definition with everyday words."
        )
    return ReferenceDocument(
        uri=METRIC_URI_PREFIX + name, mime_type=JSON, text=metric_as_json(catalog.get(name))
    )


def glossary_document() -> ReferenceDocument:
    text = GLOSSARY_PATH.read_text(encoding="utf-8")
    logger.info("Read the glossary from %s (%d bytes).", GLOSSARY_PATH, len(text.encode("utf-8")))
    return ReferenceDocument(uri=GLOSSARY_URI, mime_type=MARKDOWN, text=text)


def data_dictionary_document() -> ReferenceDocument:
    """The FOCUS columns Sunstone's answers use and its custom columns, as Markdown, with each
    FOCUS column's type and feature level from the bundled FOCUS catalog."""
    dictionary = tomllib.loads(DATA_DICTIONARY_PATH.read_text(encoding="utf-8"))
    version = dictionary["focus_version"]
    dataset = dictionary["focus_dataset"]
    focus_columns = json.loads(FOCUS_CATALOG_PATH.read_text(encoding="utf-8"))["versions"][
        version
    ]["datasets"][dataset]
    lines = [
        "# Sunstone data dictionary",
        "",
        f"Charges are FOCUS {version} ({dataset} dataset). Types and feature levels are from "
        "the FOCUS specification (CC BY 4.0); Sunstone stores each column in snake case.",
        "",
        "## FOCUS columns used",
        "",
        "| Column | Type | Feature level | Stored as | Meaning |",
        "| --- | --- | --- | --- | --- |",
    ]
    for column in dictionary["focus_columns"]:
        spec = focus_columns.get(column["name"], {})
        lines.append(
            f"| {column['name']} | {spec.get('type', '?')} | {spec.get('feature_level', '?')} "
            f"| {column['stored_as']} | {column['meaning']} |"
        )
    lines += [
        "",
        "## Sunstone's custom columns",
        "",
        "Custom columns carry the `x_` prefix FOCUS reserves for extensions. In PostgreSQL they "
        "are stored under the names shown, after the FOCUS columns, in sunstone.v_cost_allocated.",
        "",
        "| Column | Stored as | Meaning |",
        "| --- | --- | --- |",
    ]
    for column in dictionary["custom_columns"]:
        lines.append(f"| {column['name']} | {column['stored_as']} | {column['meaning']} |")
    return ReferenceDocument(uri=DATA_DICTIONARY_URI, mime_type=MARKDOWN, text="\n".join(lines))


REFERENCE_URIS = (METRICS_URI, METRIC_URI_TEMPLATE, GLOSSARY_URI, DATA_DICTIONARY_URI)


def reference_document(uri: str) -> ReferenceDocument:
    """Any reference document by its URI."""
    uri = uri.strip()
    if uri == METRICS_URI:
        return metrics_document()
    if uri.startswith(METRIC_URI_PREFIX):
        return metric_document(uri.removeprefix(METRIC_URI_PREFIX))
    if uri == GLOSSARY_URI:
        return glossary_document()
    if uri == DATA_DICTIONARY_URI:
        return data_dictionary_document()
    raise InputNotUnderstoodError(
        f"Sunstone has no document at {uri!r}. The documents are {METRICS_URI}, "
        f"{METRIC_URI_PREFIX}<name> (such as {METRIC_URI_PREFIX}value_created), {GLOSSARY_URI} "
        f"and {DATA_DICTIONARY_URI}."
    )
