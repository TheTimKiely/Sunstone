"""Services that say how far to trust an answer: how current the data is, where a number came
from, what a metric means, and Sunstone's reference documents."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field

from sunstone.billing_status import PROVISIONAL_STATUSES, ChargeSummary, billing_month_status
from sunstone.data_access.sunstone_data import SunstoneData
from sunstone.local_time import LocalDatetime
from sunstone.metric_core.metric_catalog import MetricDefinition, metric_catalog
from sunstone.metric_core.results import SunstoneResult, source_line
from sunstone.services.everyday_names import KnownName, NameChoice, NameKind, resolve_name
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.lineage import LINEAGE, REFERENCE_SERVICES
from sunstone.services.next_steps import ResultFacts, next_steps_for
from sunstone.services.reference_documents import reference_document
from sunstone.services.result_envelope import did_you_mean_result, result_of
from sunstone.services.result_ids import REFERENCE_SNAPSHOT, decode_result_id, result_id_for
from sunstone.services.service_call_log import logged_service_call

logger = logging.getLogger(__name__)

# What each kind of data (ingestion_batch.domain) is, in words.
KIND_OF_DATA_LABELS = {
    "cost": "Bills: every provider's charges",
    "operations": "The example company's work, people, sales and finance (synthetic)",
    "usage": "AI usage records",
    "provider_usage_metric": "Usage metrics reported by providers, such as Amazon Bedrock tokens",
    "labor": "Labor records",
    "evaluation": "Evaluation runs: how accurately AI models read reviewed contracts",
}
RECENT_BILLING_MONTHS = 3  # billing months per provider shown by check_data_freshness
FILE_LOADS_SHOWN = 30
UPSTREAM_EVENT_TYPES = ("api_request", "file_download", "file_generation", "transformation")


# --------------------------------------------------------------------------------------------
# check_data_freshness
# --------------------------------------------------------------------------------------------
class KindOfDataFreshness(BaseModel):
    kind: str
    what_it_is: str
    loads: int
    last_loaded_at: LocalDatetime | None


class ProviderActivity(BaseModel):
    provider: str
    event: str = Field(description="api_request, file_download, file_generation, file_load ...")
    last_at: LocalDatetime
    latest_billing_period: str | None
    successes: int
    failures: int


class BillingMonthFreshness(BaseModel):
    provider: str
    billing_period: str
    status: str = Field(description="Open, Awaiting invoice or Invoiced.")
    charges: int
    data_through: LocalDatetime | None


class DataFreshness(BaseModel):
    rows: list[KindOfDataFreshness]
    provider_activity: list[ProviderActivity]
    billing_months: list[BillingMonthFreshness]


def _provider_activity(summary: pd.DataFrame) -> list[ProviderActivity]:
    activity = []
    for (provider, event), rows in summary.groupby(["provider", "event_type"]):
        succeeded = rows[rows["status"] == "success"]
        activity.append(
            ProviderActivity(
                provider=str(provider),
                event=str(event),
                last_at=rows["last_event_at"].max(),
                latest_billing_period=(
                    None
                    if succeeded["billing_period"].dropna().empty
                    else str(succeeded["billing_period"].dropna().max())
                ),
                successes=int(succeeded["event_count"].sum()),
                failures=int(rows.loc[rows["status"] == "failure", "event_count"].sum()),
            )
        )
    return sorted(activity, key=lambda each: each.last_at, reverse=True)


def _billing_months(months: pd.DataFrame, now: datetime) -> list[BillingMonthFreshness]:
    rows = []
    for provider, provider_months in months.groupby("ServiceProviderName"):
        recent = provider_months.sort_values("billing_period").tail(RECENT_BILLING_MONTHS)
        for month in recent.itertuples(index=False):
            summary = ChargeSummary(
                row_count=int(month.row_count),
                invoiced_row_count=int(month.invoiced_row_count),
                billing_period_end=month.billing_period_end,
                data_through=month.data_through,
                charge_days=frozenset(),
                billed_cost_by_currency={},
            )
            rows.append(
                BillingMonthFreshness(
                    provider=str(provider),
                    billing_period=str(month.billing_period),
                    status=billing_month_status(summary, now),
                    charges=int(month.row_count),
                    data_through=month.data_through,
                )
            )
    return rows


@logged_service_call
def check_data_freshness(
    *, data: SunstoneData, now: datetime | None = None
) -> SunstoneResult[DataFreshness]:
    """When each kind of data was last loaded, the latest downloads and loads per provider
    (from the provenance log), and whether each recent billing month is final."""
    now = now or datetime.now(UTC)
    snapshot = data.snapshot()
    summary = data.provenance_summary()
    months = _billing_months(data.billing_months(), now)
    answer = DataFreshness(
        rows=[
            KindOfDataFreshness(
                kind=loads.kind,
                what_it_is=KIND_OF_DATA_LABELS.get(loads.kind, loads.kind),
                loads=loads.batch_count,
                last_loaded_at=loads.last_loaded_at,
            )
            for loads in snapshot.loads
        ],
        provider_activity=_provider_activity(summary),
        billing_months=months,
    )
    caveats = []
    provisional = [month for month in months if month.status in PROVISIONAL_STATUSES]
    if provisional:
        caveats.append(
            "Provisional billing months (the provider can still add or correct charges): "
            + ", ".join(
                f"{month.provider} {month.billing_period} ({month.status.lower()})"
                for month in provisional
            )
            + "."
        )
    failures = [each for each in answer.provider_activity if each.failures]
    if failures:
        caveats.append(
            "The provenance log records failed steps: "
            + ", ".join(f"{each.provider} {each.event} ({each.failures})" for each in failures)
            + ". Later successful steps may have replaced them."
        )
    return result_of(
        "check_data_freshness",
        inputs={},
        snapshot=snapshot,
        answer=answer,
        unit="dates and times (local time)",
        period=None,
        facts=ResultFacts(service="check_data_freshness"),
        caveats=caveats,
    )


# --------------------------------------------------------------------------------------------
# trace_result
# --------------------------------------------------------------------------------------------
class QueryLineage(BaseModel):
    source: str
    sql: str


class FileLoad(BaseModel):
    provider: str
    loaded_into: str
    billing_period: str | None
    loaded_at: LocalDatetime
    file_name: str | None
    rows: int | None
    size_bytes: int | None
    sha256: str | None


class UpstreamEvent(BaseModel):
    provider: str
    event: str
    billing_period: str | None
    last_at: LocalDatetime
    events: int


class MetricFormula(BaseModel):
    name: str
    title: str
    formula: str
    version: int
    code: str | None


class ResultLineage(BaseModel):
    service: str
    inputs: dict[str, Any]
    snapshot_of_the_answer: str
    current_snapshot: str
    data_unchanged_since: bool = Field(
        description="True when no data has been loaded since the answer was computed."
    )
    rows: list[QueryLineage] = Field(description="The queries the service runs, in order.")
    file_loads: list[FileLoad] = Field(
        description="The latest loads of the files behind those tables, newest first."
    )
    upstream_events: list[UpstreamEvent] = Field(
        description="The API calls, downloads and generations those files came from."
    )
    metrics: list[MetricFormula]


def _latest_file_loads(loads: pd.DataFrame) -> list[FileLoad]:
    """The newest load per provider, table and billing month, newest first."""
    keys = ["provider", "destination", "billing_period"]
    latest = (
        loads.assign(billing_period=loads["billing_period"].fillna(""))
        .sort_values("event_time_utc", ascending=False)
        .drop_duplicates(keys)
        .head(FILE_LOADS_SHOWN)
    )
    return [
        FileLoad(
            provider=str(load.provider),
            loaded_into=str(load.destination),
            billing_period=load.billing_period or None,
            loaded_at=load.event_time_utc,
            file_name=load.source_file_name,
            rows=None if pd.isna(load.row_count) else int(load.row_count),
            size_bytes=None if pd.isna(load.size_bytes) else int(load.size_bytes),
            sha256=load.sha256,
        )
        for load in latest.itertuples(index=False)
    ]


def _upstream_events(summary: pd.DataFrame, providers: set[str]) -> list[UpstreamEvent]:
    succeeded = summary[
        (summary["status"] == "success")
        & summary["event_type"].isin(UPSTREAM_EVENT_TYPES)
        & summary["provider"].isin(providers)
    ]
    return [
        UpstreamEvent(
            provider=str(event.provider),
            event=str(event.event_type),
            billing_period=None if pd.isna(event.billing_period) else str(event.billing_period),
            last_at=event.last_event_at,
            events=int(event.event_count),
        )
        for event in succeeded.sort_values("last_event_at", ascending=False)
        .head(FILE_LOADS_SHOWN)
        .itertuples(index=False)
    ]


@logged_service_call
def trace_result(result_id: str, *, data: SunstoneData) -> SunstoneResult[ResultLineage]:
    """Where an answer came from: its service and inputs, whether the data has changed since,
    the queries behind it, the files and API calls those tables were loaded from (provenance
    log), and the formula of each metric."""
    decoded = decode_result_id(result_id)
    snapshot = data.snapshot()
    catalog = metric_catalog()
    if decoded.service in REFERENCE_SERVICES:
        lineage = None
    elif decoded.service in LINEAGE:
        lineage = LINEAGE[decoded.service]
    else:
        raise InputNotUnderstoodError(
            f"Result ID {result_id!r} names service {decoded.service!r}, which this build of "
            "Sunstone does not have."
        )
    loads = data.file_loads(lineage.loaded_tables) if lineage else pd.DataFrame()
    file_loads = _latest_file_loads(loads) if lineage and not loads.empty else []
    upstream = (
        _upstream_events(data.provenance_summary(), {load.provider for load in file_loads})
        if file_loads
        else []
    )
    is_current = decoded.snapshot_version in (snapshot.version, REFERENCE_SNAPSHOT)
    answer = ResultLineage(
        service=decoded.service,
        inputs=decoded.inputs,
        snapshot_of_the_answer=decoded.snapshot_version,
        current_snapshot=snapshot.version,
        data_unchanged_since=is_current,
        rows=[QueryLineage(source=query.source, sql=query.sql) for query in lineage.queries]
        if lineage
        else [],
        file_loads=file_loads,
        upstream_events=upstream,
        metrics=[
            MetricFormula(
                name=name,
                title=catalog.get(name).title,
                formula=catalog.get(name).formula,
                version=catalog.get(name).version,
                code=catalog.get(name).code,
            )
            for name in (lineage.metrics if lineage else ())
        ],
    )
    caveats = []
    if decoded.service in REFERENCE_SERVICES:
        caveats.append(
            "This answer reads no loaded data, only Sunstone's reference files: the four paths, "
            "the metric catalog, the glossary and the data dictionary."
        )
    if not is_current:
        caveats.append(
            "Data has been loaded since this answer was computed, so its figures may have "
            "changed: call the tool again with the same inputs for current figures."
        )
    if lineage and not file_loads:
        caveats.append("The provenance log has no file loads for these tables.")
    return result_of(
        "trace_result",
        inputs={"result_id": result_id},
        snapshot=snapshot,
        answer=answer,
        unit="lineage",
        period=None,
        facts=ResultFacts(service="trace_result"),
        caveats=caveats,
    )


# --------------------------------------------------------------------------------------------
# get_metric_definition and get_reference_document
# --------------------------------------------------------------------------------------------
def known_metrics() -> list[KnownName]:
    """Every catalog metric, by its catalog name and title, with its aliases."""
    return [
        KnownName(
            kind=NameKind.METRIC,
            id=metric.name,
            name=metric.title,
            aliases=(metric.name.replace("_", " "), *metric.aliases),
        )
        for metric in metric_catalog().metrics.values()
    ]


@logged_service_call
def get_metric_definition(name: str) -> SunstoneResult[MetricDefinition | NameChoice]:
    """A metric's catalog entry: plain meaning, formula, unit, owner and version. Everyday
    words work ("ROI", "time saved"); when they fit several metrics, the options come back."""
    found = resolve_name(name, known_metrics(), NameKind.METRIC)
    if not isinstance(found, KnownName):
        return did_you_mean_result(
            "get_metric_definition",
            query=name,
            options=found,
            input_name="name",
            other_inputs={},
            snapshot_version=REFERENCE_SNAPSHOT,
        )
    metric = metric_catalog().get(found.id)
    result_id = result_id_for("get_metric_definition", {"name": metric.name}, REFERENCE_SNAPSHOT)
    return SunstoneResult[MetricDefinition](
        result_id=result_id,
        source=source_line("get_metric_definition", result_id),
        answer=metric,
        unit="definition",
        period=None,
        as_of=None,
        next_steps=next_steps_for(
            ResultFacts(service="get_metric_definition", result_id=result_id)
        ),
    )


class ReferenceDocumentText(BaseModel):
    uri: str
    mime_type: str
    text: str


@logged_service_call
def get_reference_document(uri: str) -> SunstoneResult[ReferenceDocumentText]:
    """Any of Sunstone's reference documents by URI, for chat apps that only use tools."""
    document = reference_document(uri)
    result_id = result_id_for("get_reference_document", {"uri": document.uri}, REFERENCE_SNAPSHOT)
    return SunstoneResult[ReferenceDocumentText](
        result_id=result_id,
        source=source_line("get_reference_document", result_id),
        answer=ReferenceDocumentText(
            uri=document.uri, mime_type=document.mime_type, text=document.text
        ),
        unit="document",
        period=None,
        as_of=None,
        next_steps=next_steps_for(
            ResultFacts(service="get_reference_document", result_id=result_id)
        ),
    )
