"""SunstoneData held in memory: for tests, and for the example company's CSV files.

InMemorySunstoneData answers the same methods as PostgresSunstoneData from frames it was given.
from_company_files builds one from the folder of CSV files the example company generator
writes, such as tests/data/example_company. Those files are synthetic, and their bill has
BilledCost and EffectiveCost only, so ListCost and ContractedCost are missing (None), not zero.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from sunstone import company_tables
from sunstone.data_access.data_snapshot import (
    COST_DATA,
    OPERATIONS_DATA,
    SNAPSHOT_VERSION_LENGTH,
    DataLoads,
    DataSnapshot,
)
from sunstone.data_access.source_reads import SourceRead, record_source_read
from sunstone.data_access.sunstone_data import CHARGE_COLUMNS

logger = logging.getLogger(__name__)

PROVENANCE_SUMMARY_COLUMNS = [
    "provider",
    "event_type",
    "status",
    "billing_period",
    "event_count",
    "last_event_at",
]
FILE_LOAD_COLUMNS = [
    "provider",
    "destination",
    "billing_period",
    "event_time_utc",
    "row_count",
    "size_bytes",
    "sha256",
    "source_file_name",
]
BILLING_MONTH_COLUMNS = [
    "ServiceProviderName",
    "billing_period",
    "row_count",
    "invoiced_row_count",
    "billing_period_end",
    "data_through",
]


@dataclass
class InMemorySunstoneData:
    """The data the services read, held in memory. Methods return copies."""

    snapshot_of_data: DataSnapshot
    charge_rows: pd.DataFrame  # CHARGE_COLUMNS
    billing_month_rows: pd.DataFrame  # BILLING_MONTH_COLUMNS
    group_name_rows: pd.DataFrame  # kind, id, name, division_id
    prepared_company_tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    provenance_summary_rows: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=PROVENANCE_SUMMARY_COLUMNS)
    )
    file_load_rows: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=FILE_LOAD_COLUMNS)
    )
    description: str = "Sunstone data held in memory"

    def _read(self, source: str, frame: pd.DataFrame) -> pd.DataFrame:
        record_source_read(
            SourceRead(
                source=source,
                rows=len(frame),
                size_bytes=len(frame.to_csv(index=False).encode("utf-8")),
            ),
            "Sunstone's services (in memory)",
        )
        return frame.copy()

    def snapshot(self) -> DataSnapshot:
        return self.snapshot_of_data

    def charges(self) -> pd.DataFrame:
        return self._read(f"{self.description}: charges", self.charge_rows[CHARGE_COLUMNS])

    def billing_months(self) -> pd.DataFrame:
        return self._read(f"{self.description}: billing months", self.billing_month_rows)

    def group_names(self) -> pd.DataFrame:
        return self._read(f"{self.description}: names", self.group_name_rows)

    def company_tables(self) -> dict[str, pd.DataFrame]:
        return {
            name: self._read(f"{self.description}: {name}", frame)
            for name, frame in self.prepared_company_tables.items()
        }

    def provenance_summary(self) -> pd.DataFrame:
        return self._read(f"{self.description}: provenance", self.provenance_summary_rows)

    def file_loads(self, destinations: Sequence[str]) -> pd.DataFrame:
        loads = self.file_load_rows
        return self._read(
            f"{self.description}: file loads", loads[loads["destination"].isin(destinations)]
        )

    @classmethod
    def from_company_files(cls, directory: Path) -> InMemorySunstoneData:
        """The example company's generated CSV files, such as tests/data/example_company.

        The snapshot is a hash of the files' bytes; as_of is when the newest file was written.
        """
        tables = company_tables.load_input_tables(directory)
        charges_file = directory / "billing_charges.csv"
        charges = charges_from_company_file(charges_file)
        files = sorted(directory.glob("*.csv"))
        digest = hashlib.sha256()
        for path in files:
            digest.update(path.name.encode("utf-8"))
            digest.update(path.read_bytes())
        written_at = datetime.fromtimestamp(max(path.stat().st_mtime for path in files), UTC)
        # The files' own hash, not a count of loads, tells two folders apart.
        snapshot = DataSnapshot(
            version=digest.hexdigest()[:SNAPSHOT_VERSION_LENGTH],
            loads=(
                DataLoads(kind=COST_DATA, batch_count=1, last_loaded_at=written_at),
                DataLoads(kind=OPERATIONS_DATA, batch_count=1, last_loaded_at=written_at),
            ),
            provenance_event_count=0,
            last_provenance_event_at=None,
        )
        return cls(
            snapshot_of_data=snapshot,
            charge_rows=charges,
            billing_month_rows=billing_months_of(charges_file),
            group_name_rows=group_names_of(tables),
            prepared_company_tables=tables,
            description=f"the example company's files in {directory.name}",
        )


def charges_from_company_file(path: Path) -> pd.DataFrame:
    """The generator's billing_charges.csv in CHARGE_COLUMNS, amounts as exact Decimals read
    from the file's text."""
    rows = pd.read_csv(path, dtype={"BilledCost": str, "EffectiveCost": str})
    tags = rows["Tags"].map(json.loads)
    division = tags.map(lambda tag: tag.get("division"))
    charges = pd.DataFrame(
        {
            "ServiceProviderName": rows["ServiceProviderName"],
            "ServiceCategory": rows["ServiceCategory"].where(
                rows["ServiceCategory"].notna(), None
            ),
            "ServiceName": rows["ServiceName"],
            "ChargeCategory": rows["ChargeCategory"],
            "charge_period_start": pd.to_datetime(
                rows["ChargePeriodStart"], utc=True
            ).dt.tz_localize(None),
            "billing_period": rows["BillingPeriodStart"].str[:7],
            "BilledCost": rows["BilledCost"].map(Decimal),
            "EffectiveCost": rows["EffectiveCost"].map(Decimal),
            "ListCost": None,
            "ContractedCost": None,
            "BillingCurrency": rows["BillingCurrency"],
            "division_id": division,
            "project_id": tags.map(lambda tag: tag.get("project")),
            "use_case_id": tags.map(lambda tag: tag.get("use_case")),
            "allocation_method": division.map(
                lambda value: "untagged" if value is None else "tag"
            ),
            "is_example_company": True,
        }
    )
    logger.info("Read %d charges from %s.", len(charges), path)
    return charges[CHARGE_COLUMNS]


def billing_months_of(path: Path) -> pd.DataFrame:
    """Per provider and billing month of a generated bill. The generator writes no InvoiceId,
    so every month counts as not yet invoiced."""
    rows = pd.read_csv(
        path, usecols=["ServiceProviderName", "BillingPeriodStart", "ChargePeriodEnd"]
    )
    rows["billing_period"] = rows["BillingPeriodStart"].str[:7]
    rows["ChargePeriodEnd"] = pd.to_datetime(rows["ChargePeriodEnd"], utc=True)
    months = rows.groupby(["ServiceProviderName", "billing_period"], as_index=False).agg(
        row_count=("ChargePeriodEnd", "size"), data_through=("ChargePeriodEnd", "max")
    )
    months["invoiced_row_count"] = 0
    months["billing_period_end"] = pd.to_datetime(
        months["billing_period"] + "-01", utc=True
    ) + pd.offsets.MonthBegin(1)
    return months[BILLING_MONTH_COLUMNS]


def group_names_of(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """The names of the divisions, projects and use cases in the company's tables."""
    divisions = tables["divisions"]
    projects = tables["projects"]
    use_cases = tables["use_cases"]
    return pd.concat(
        [
            pd.DataFrame(
                {
                    "kind": "division",
                    "id": divisions["division_id"],
                    "name": divisions["division_name"],
                    "division_id": divisions["division_id"],
                }
            ),
            pd.DataFrame(
                {
                    "kind": "project",
                    "id": projects["project_id"],
                    "name": projects["project_name"],
                    "division_id": projects["division_id"],
                }
            ),
            pd.DataFrame(
                {
                    "kind": "use_case",
                    "id": use_cases["use_case_id"],
                    "name": use_cases["name"],
                    "division_id": use_cases["division"],
                }
            ),
        ],
        ignore_index=True,
    )
