"""A small, hand-built Sunstone dataset for the service tests. Synthetic: invented charges,
loads and provenance events, with no real account, bucket or billing figure.

The charges, with the figures the spend tests expect worked out by hand (EffectiveCost, USD):

    October 2026, AI services:     Bedrock 100.00 + assistant seats 50.00          = 150.00
    November 2026, AI services:    Bedrock 150.25 + Bedrock untagged 30.10
                                   + assistant seats 50.00 + Bedrock credit -10.00  = 220.35
      by provider:                 AWS 170.35, Example AI Vendor 50.00
      by team:                     Customer Support 140.25, Engineering 50.00, Untagged 30.10
      change against October:      +70.35, +46.9%
    November, plus cloud services that support AI (EC2 tagged to a use case, 400.00) = 620.35
    November, every charge (plus S3 with no use case, 25.00)                       = 645.35
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pandas as pd

from sunstone.data_access.data_snapshot import DataLoads, data_snapshot
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.data_access.sunstone_data import CHARGE_COLUMNS

AI = "AI and Machine Learning"


def _charge(
    provider,
    category,
    service,
    charge_category,
    start,
    effective,
    division=None,
    use_case=None,
    *,
    billed=None,
    list_cost=None,
    contracted=None,
):
    effective = Decimal(effective)
    return {
        "ServiceProviderName": provider,
        "ServiceCategory": category,
        "ServiceName": service,
        "ChargeCategory": charge_category,
        "charge_period_start": pd.Timestamp(start),
        "billing_period": start[:7],
        "BilledCost": Decimal(billed) if billed is not None else effective,
        "EffectiveCost": effective,
        "ListCost": None if list_cost is None else Decimal(list_cost),
        "ContractedCost": None if contracted is None else Decimal(contracted),
        "BillingCurrency": "USD",
        "division_id": division,
        "project_id": None,
        "use_case_id": use_case,
        "allocation_method": "untagged" if division is None else "tag",
        "is_example_company": True,
    }


CHARGES = pd.DataFrame(
    [
        _charge(
            "AWS",
            AI,
            "Amazon Bedrock",
            "Usage",
            "2026-10-05",
            "100.00",
            "DIV-SUPPORT",
            "UC-SUPPORT-01",
            list_cost="120.00",
            contracted="110.00",
        ),
        _charge(
            "Example AI Vendor",
            AI,
            "AI assistant seats",
            "Purchase",
            "2026-10-01",
            "50.00",
            "DIV-ENG",
            "UC-ENG-01",
            list_cost="50.00",
            contracted="50.00",
        ),
        _charge(
            "AWS",
            AI,
            "Amazon Bedrock",
            "Usage",
            "2026-11-03",
            "150.25",
            "DIV-SUPPORT",
            "UC-SUPPORT-01",
            list_cost="180.00",
            contracted="160.00",
        ),
        _charge(
            "AWS",
            AI,
            "Amazon Bedrock",
            "Usage",
            "2026-11-20",
            "30.10",
            list_cost="36.00",
            contracted="32.00",
        ),
        _charge(
            "Example AI Vendor",
            AI,
            "AI assistant seats",
            "Purchase",
            "2026-11-01",
            "50.00",
            "DIV-ENG",
            "UC-ENG-01",
            list_cost="50.00",
            contracted="50.00",
        ),
        _charge(
            "AWS",
            AI,
            "Amazon Bedrock",
            "Credit",
            "2026-11-25",
            "-10.00",
            "DIV-SUPPORT",
            "UC-SUPPORT-01",
            list_cost="0.00",
            contracted="-10.00",
        ),
        _charge(
            "AWS",
            "Compute",
            "Amazon EC2",
            "Usage",
            "2026-11-10",
            "400.00",
            "DIV-SUPPORT",
            "UC-SUPPORT-01",
            list_cost="420.00",
            contracted="410.00",
        ),
        _charge(
            "AWS",
            "Storage",
            "Amazon S3",
            "Usage",
            "2026-11-12",
            "25.00",
            list_cost="25.00",
            contracted="25.00",
        ),
    ]
)[CHARGE_COLUMNS]

BILLING_MONTHS = pd.DataFrame(
    [
        (
            "AWS",
            "2026-10",
            1,
            1,
            datetime(2026, 11, 1, tzinfo=UTC),
            datetime(2026, 10, 6, tzinfo=UTC),
        ),
        (
            "AWS",
            "2026-11",
            5,
            0,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 11, 26, tzinfo=UTC),
        ),
        (
            "Example AI Vendor",
            "2026-10",
            1,
            1,
            datetime(2026, 11, 1, tzinfo=UTC),
            datetime(2026, 11, 1, tzinfo=UTC),
        ),
        (
            "Example AI Vendor",
            "2026-11",
            1,
            0,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 1, tzinfo=UTC),
        ),
    ],
    columns=[
        "ServiceProviderName",
        "billing_period",
        "row_count",
        "invoiced_row_count",
        "billing_period_end",
        "data_through",
    ],
)

GROUP_NAMES = pd.DataFrame(
    [
        ("division", "DIV-SUPPORT", "Customer Support", "DIV-SUPPORT"),
        ("division", "DIV-ENG", "Engineering", "DIV-ENG"),
        ("use_case", "UC-SUPPORT-01", "Support reply drafting", "DIV-SUPPORT"),
        ("use_case", "UC-ENG-01", "Coding assistant", "DIV-ENG"),
    ],
    columns=["kind", "id", "name", "division_id"],
)

COST_LOADED_AT = datetime(2026, 12, 7, 1, 39, tzinfo=UTC)
OPERATIONS_LOADED_AT = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

PROVENANCE_SUMMARY = pd.DataFrame(
    [
        (
            "aws",
            "file_download",
            "success",
            "2026-11",
            2,
            datetime(2026, 12, 7, 1, 30, tzinfo=UTC),
        ),
        (
            "aws",
            "file_download",
            "failure",
            "2026-11",
            1,
            datetime(2026, 12, 6, 1, 30, tzinfo=UTC),
        ),
        ("aws", "file_load", "success", "2026-11", 2, datetime(2026, 12, 7, 1, 39, tzinfo=UTC)),
        (
            "example",
            "file_generation",
            "success",
            None,
            1,
            datetime(2026, 12, 6, 8, 50, tzinfo=UTC),
        ),
    ],
    columns=["provider", "event_type", "status", "billing_period", "event_count", "last_event_at"],
)

FILE_LOADS = pd.DataFrame(
    [
        (
            "aws",
            "sunstone.fact_cost",
            "2026-11",
            datetime(2026, 12, 7, 1, 39, tzinfo=UTC),
            5,
            2048,
            "a" * 64,
            "focus_2026-11.parquet",
        ),
        (
            "aws",
            "sunstone.fact_cost",
            "2026-11",
            datetime(2026, 12, 1, 1, 39, tzinfo=UTC),
            4,
            1900,
            "b" * 64,
            "focus_2026-11.parquet",
        ),
        (
            "example",
            "sunstone.fact_task",
            None,
            datetime(2026, 12, 6, 9, 0, tzinfo=UTC),
            120,
            9000,
            "c" * 64,
            "tasks.csv",
        ),
    ],
    columns=[
        "provider",
        "destination",
        "billing_period",
        "event_time_utc",
        "row_count",
        "size_bytes",
        "sha256",
        "source_file_name",
    ],
)


def small_sunstone_data(*, provenance_event_count: int = 6) -> InMemorySunstoneData:
    """The fixture. A different provenance_event_count gives a different data snapshot."""
    return InMemorySunstoneData(
        snapshot_of_data=data_snapshot(
            [
                DataLoads("cost", 3, COST_LOADED_AT),
                DataLoads("operations", 2, OPERATIONS_LOADED_AT),
            ],
            provenance_event_count,
            COST_LOADED_AT,
        ),
        charge_rows=CHARGES,
        billing_month_rows=BILLING_MONTHS,
        group_name_rows=GROUP_NAMES,
        provenance_summary_rows=PROVENANCE_SUMMARY,
        file_load_rows=FILE_LOADS,
        description="the service tests' fixture",
    )
