"""Download Amazon Bedrock's usage metrics from Amazon CloudWatch, and save them unchanged.

Amazon Bedrock reports every model call to CloudWatch within minutes: how many calls
(Invocations) and how many input and output tokens they used, per model and region. This is
usage measured by AWS's monitoring, not by its billing system, and it arrives a day or two
before the same usage reaches the AWS FOCUS export. Comparing the two is an independent
check of the bill: the export meters Bedrock tokens in ConsumedQuantity, in units of
1000 Tokens.

One run reads hourly totals for one billing month (start included, end excluded, up to the
last full hour) and saves CloudWatch's answers in one JSON file under
data/raw/aws-cloudwatch/<billing period>/, with a metadata file beside it.

CloudWatch charges $0.01 per 1,000 metrics requested with GetMetricData. A month for a few
models is a few dozen metrics, so a run costs well under a tenth of a cent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sunstone.config import DOWNLOAD_TIME_FORMAT
from sunstone.logging_setup import human_size
from sunstone.provenance import ProvenanceRun
from sunstone.provider_billing import billing_month_snapshot_key, metadata_path_for

logger = logging.getLogger(__name__)

PROVIDER = "aws"
NAMESPACE = "AWS/Bedrock"
SERVICE_NAME = "Amazon Bedrock"
SOURCE_SYSTEM = f"aws-cloudwatch:{NAMESPACE}"
RAW_FOLDER_NAME = "aws-cloudwatch"
HOUR_SECONDS = 3600
# The Bedrock metrics that are summed per hour, with the unit each counts. Latency is left
# out: a sum of latencies means nothing. Cache metrics exist only for models that cache.
SUMMED_METRIC_UNITS = {
    "Invocations": "Count",
    "InputTokenCount": "Tokens",
    "OutputTokenCount": "Tokens",
    "CacheReadInputTokenCount": "Tokens",
    "CacheWriteInputTokenCount": "Tokens",
    "InvocationClientErrors": "Count",
    "InvocationServerErrors": "Count",
    "InvocationThrottles": "Count",
}
# GetMetricData costs $0.01 per 1,000 metrics requested (Amazon CloudWatch pricing).
COST_PER_METRIC_REQUESTED_USD = Decimal("0.00001")
MAXIMUM_QUERIES_PER_REQUEST = 500  # a GetMetricData limit
# ListMetrics only returns metrics with data in the last two weeks.
LIST_METRICS_LOOKBACK = timedelta(days=14)
# The IAM permissions this download needs, named in the error when AWS refuses one.
REQUIRED_PERMISSIONS = "cloudwatch:ListMetrics and cloudwatch:GetMetricData"


@dataclass(frozen=True)
class MetricQuery:
    """One metric to read: a model's metric in one region."""

    query_id: str  # GetMetricData needs an ID that starts with a lowercase letter
    region_id: str
    model_id: str
    metric_name: str


@dataclass(frozen=True)
class UsageDownload:
    """What one run found and saved."""

    billing_period: str
    queries: tuple[MetricQuery, ...]
    json_path: Path | None  # None for a dry run, or when nothing was found
    metadata_path: Path | None
    data_point_count: int


def month_window(billing_period: str, now: datetime) -> tuple[datetime, datetime]:
    """The billing month's start, and its end capped at the last full hour before now.

    Start is included and end is not, matching FOCUS charge periods. The current hour is
    left out because CloudWatch is still adding to it.
    """
    start = datetime.strptime(billing_period, "%Y-%m").replace(tzinfo=UTC)
    next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    last_full_hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    end = min(next_month, last_full_hour)
    if end <= start:
        raise ValueError(f"Billing period {billing_period} has not started yet; nothing to read.")
    return start, end


def find_metric_queries(
    cloudwatch_by_region: dict[str, Any],
    provenance_run: ProvenanceRun,
    billing_period: str,
) -> tuple[list[MetricQuery], dict[str, list[dict[str, Any]]]]:
    """List the Bedrock models with metrics in each region, and the queries to read them.

    Returns the queries and, per region, the metrics exactly as ListMetrics returned them.
    """
    queries: list[MetricQuery] = []
    listed_by_region: dict[str, list[dict[str, Any]]] = {}
    for region_id, cloudwatch in cloudwatch_by_region.items():
        started = time.monotonic()
        source = f"CloudWatch ListMetrics {NAMESPACE} {region_id}"
        try:
            listed = [
                metric
                for page in cloudwatch.get_paginator("list_metrics").paginate(
                    Namespace=NAMESPACE, Dimensions=[{"Name": "ModelId"}]
                )
                for metric in page.get("Metrics", [])
            ]
        except Exception as err:
            provenance_run.record_event(
                event_type="api_request",
                provider=PROVIDER,
                source=source,
                status="failure",
                request_parameters={"Namespace": NAMESPACE, "Region": region_id},
                billing_period=billing_period,
                duration_seconds=time.monotonic() - started,
                error_message=f"{type(err).__name__}: {err}",
            )
            raise RuntimeError(
                f"Could not list the {NAMESPACE} metrics in {region_id}. The AWS profile needs "
                f"{REQUIRED_PERMISSIONS}."
            ) from err
        provenance_run.record_event(
            event_type="api_request",
            provider=PROVIDER,
            source=source,
            status="success",
            request_parameters={"Namespace": NAMESPACE, "Region": region_id},
            row_count=len(listed),
            billing_period=billing_period,
            duration_seconds=time.monotonic() - started,
        )
        listed_by_region[region_id] = listed
        for metric in listed:
            dimensions = {d["Name"]: d["Value"] for d in metric.get("Dimensions", [])}
            # Only the per-model totals: the metric's one dimension is ModelId.
            if set(dimensions) != {"ModelId"} or metric["MetricName"] not in SUMMED_METRIC_UNITS:
                continue
            queries.append(
                MetricQuery(
                    query_id=f"m{len(queries)}",
                    region_id=region_id,
                    model_id=dimensions["ModelId"],
                    metric_name=metric["MetricName"],
                )
            )
        logger.info(
            "Listed %d %s metric(s) in %s; %d are per-model usage totals to read.",
            len(listed),
            NAMESPACE,
            region_id,
            sum(1 for query in queries if query.region_id == region_id),
        )
    return queries, listed_by_region


def read_metric_data(
    cloudwatch: Any,
    queries: list[MetricQuery],
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """Read hourly sums for the queries of one region, following NextToken.

    Returns CloudWatch's MetricDataResults unchanged, except that timestamps become text.
    """
    results: list[dict[str, Any]] = []
    for first in range(0, len(queries), MAXIMUM_QUERIES_PER_REQUEST):
        batch = queries[first : first + MAXIMUM_QUERIES_PER_REQUEST]
        request = {
            "MetricDataQueries": [
                {
                    "Id": query.query_id,
                    "MetricStat": {
                        "Metric": {
                            "Namespace": NAMESPACE,
                            "MetricName": query.metric_name,
                            "Dimensions": [{"Name": "ModelId", "Value": query.model_id}],
                        },
                        "Period": HOUR_SECONDS,
                        "Stat": "Sum",
                    },
                }
                for query in batch
            ],
            "StartTime": start,
            "EndTime": end,
            "ScanBy": "TimestampAscending",
        }
        while True:
            answer = cloudwatch.get_metric_data(**request)
            for result in answer.get("MetricDataResults", []):
                results.append(
                    {
                        **result,
                        "Timestamps": [stamp.isoformat() for stamp in result["Timestamps"]],
                        "Values": [float(value) for value in result["Values"]],
                    }
                )
            if not answer.get("NextToken"):
                break
            request["NextToken"] = answer["NextToken"]
    return results


def download_bedrock_usage(
    cloudwatch_by_region: dict[str, Any],
    provenance_run: ProvenanceRun,
    raw_data_dir: Path,
    billing_period: str,
    now: datetime,
    *,
    dry_run: bool = False,
) -> UsageDownload:
    """Find the month's Bedrock usage metrics in each region and save them unchanged.

    A dry run only lists the models with metrics; it reads no data and saves nothing.
    """
    start, end = month_window(billing_period, now)
    if now - start > LIST_METRICS_LOOKBACK:
        logger.warning(
            "CloudWatch only lists metrics with data in the last two weeks, so a model used "
            "in billing period %s but not since %s will be missed.",
            billing_period,
            (now - LIST_METRICS_LOOKBACK).date(),
        )
    queries, listed_by_region = find_metric_queries(
        cloudwatch_by_region, provenance_run, billing_period
    )
    estimated_cost = len(queries) * COST_PER_METRIC_REQUESTED_USD
    logger.info(
        "Found %d Bedrock usage metric(s) to read for billing period %s (%s to %s), costing "
        "about %s USD.",
        len(queries),
        billing_period,
        start.isoformat(),
        end.isoformat(),
        estimated_cost,
    )
    if dry_run or not queries:
        return UsageDownload(billing_period, tuple(queries), None, None, 0)

    started = time.monotonic()
    results_by_region = {}
    for region_id, cloudwatch in cloudwatch_by_region.items():
        region_queries = [query for query in queries if query.region_id == region_id]
        if not region_queries:
            continue
        try:
            results_by_region[region_id] = read_metric_data(cloudwatch, region_queries, start, end)
        except Exception as err:
            provenance_run.record_event(
                event_type="api_request",
                provider=PROVIDER,
                source=f"CloudWatch GetMetricData {NAMESPACE} {region_id}",
                status="failure",
                request_parameters={"Region": region_id, "MetricCount": len(region_queries)},
                billing_period=billing_period,
                duration_seconds=time.monotonic() - started,
                error_message=f"{type(err).__name__}: {err}",
            )
            raise RuntimeError(
                f"Could not read the {NAMESPACE} metrics in {region_id}. The AWS profile needs "
                f"{REQUIRED_PERMISSIONS}."
            ) from err
    data_point_count = sum(
        len(result["Values"]) for results in results_by_region.values() for result in results
    )
    provenance_run.record_event(
        event_type="api_request",
        provider=PROVIDER,
        source=f"CloudWatch GetMetricData {NAMESPACE}",
        status="success",
        request_parameters={
            "Regions": sorted(results_by_region),
            "MetricCount": len(queries),
            "EstimatedCostUsd": str(estimated_cost),
        },
        row_count=data_point_count,
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
    )
    json_path, metadata_path = _save_download(
        raw_data_dir,
        billing_period,
        now,
        start,
        end,
        queries,
        listed_by_region,
        results_by_region,
        data_point_count,
        provenance_run,
    )
    return UsageDownload(
        billing_period, tuple(queries), json_path, metadata_path, data_point_count
    )


def _save_download(
    raw_data_dir: Path,
    billing_period: str,
    now: datetime,
    start: datetime,
    end: datetime,
    queries: list[MetricQuery],
    listed_by_region: dict[str, list[dict[str, Any]]],
    results_by_region: dict[str, list[dict[str, Any]]],
    data_point_count: int,
    provenance_run: ProvenanceRun,
) -> tuple[Path, Path]:
    """Write the JSON file and then its metadata file, neither overwriting an earlier one."""
    download_time = now.astimezone(UTC).strftime(DOWNLOAD_TIME_FORMAT)
    json_path = (
        raw_data_dir
        / RAW_FOLDER_NAME
        / billing_period
        / f"aws-bedrock-metrics_{billing_period}_{download_time}.json"
    )
    document = {
        "Namespace": NAMESPACE,
        "BillingPeriod": billing_period,
        "StartTime": start.isoformat(),
        "EndTime": end.isoformat(),
        "PeriodSeconds": HOUR_SECONDS,
        "Stat": "Sum",
        "Queries": [asdict(query) for query in queries],
        "ListMetrics": listed_by_region,
        "MetricDataResults": results_by_region,
    }
    data = json.dumps(document, indent=2, default=str).encode("utf-8")
    metadata = {
        # provider_usage.ingest_provider_usage_metrics checks these against the JSON file.
        "SourceSystem": SOURCE_SYSTEM,
        "SnapshotKey": billing_month_snapshot_key(billing_period),
        "SourceSha256": hashlib.sha256(data).hexdigest(),
        "RecordCount": data_point_count,
        "Provider": PROVIDER,
        "BillingPeriod": billing_period,
        "DownloadedAtUtc": now.astimezone(UTC).isoformat(),
        "Regions": sorted(results_by_region),
        "ProvenanceRunId": provenance_run.run_id,
    }
    metadata_path = metadata_path_for(json_path)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with json_path.open("xb") as json_file:
        json_file.write(data)
    with metadata_path.open("x", encoding="utf-8") as metadata_file:
        json.dump(metadata, metadata_file, indent=2)
        metadata_file.write("\n")
    provenance_run.record_event(
        event_type="file_download",
        provider=PROVIDER,
        source=f"CloudWatch {NAMESPACE} ({', '.join(sorted(results_by_region))})",
        destination=str(json_path),
        status="success",
        row_count=data_point_count,
        size_bytes=len(data),
        sha256=metadata["SourceSha256"],
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "Saved Amazon Bedrock usage metrics for billing period %s from CloudWatch %s to %s "
        "(%s hourly data points, %s).",
        billing_period,
        NAMESPACE,
        json_path,
        f"{data_point_count:,}",
        human_size(len(data)),
    )
    return json_path, metadata_path


def usage_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per region, model, metric and hour, from a saved download.

    Each CloudWatch data point is the sum over the hour starting at its timestamp.
    """
    query_by_id = {query["query_id"]: query for query in document["Queries"]}
    rows = []
    for region_results in document["MetricDataResults"].values():
        for result in region_results:
            query = query_by_id[result["Id"]]
            for stamp, value in zip(result["Timestamps"], result["Values"], strict=True):
                period_start = datetime.fromisoformat(stamp).astimezone(UTC)
                rows.append(
                    {
                        "provider": PROVIDER,
                        "source_system": SOURCE_SYSTEM,
                        "service_name": SERVICE_NAME,
                        "region_id": query["region_id"],
                        "model_id": query["model_id"],
                        "metric_name": query["metric_name"],
                        "metric_unit": SUMMED_METRIC_UNITS[query["metric_name"]],
                        "period_start": period_start,
                        "period_end": period_start + timedelta(seconds=document["PeriodSeconds"]),
                        "metric_value": Decimal(str(value)),
                        "billing_period": document["BillingPeriod"],
                    }
                )
    return rows


def cloudwatch_clients(profile: str | None, regions: tuple[str, ...]) -> dict[str, Any]:
    """One CloudWatch client per region, using the named AWS profile."""
    import boto3  # needs the optional 'aws' extra

    session = boto3.Session(profile_name=profile)
    return {region: session.client("cloudwatch", region_name=region) for region in regions}
