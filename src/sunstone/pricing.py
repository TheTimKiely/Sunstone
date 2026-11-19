"""Dated public GCP price evidence; no estimates are written to financial facts."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sunstone.billing.gcp_audit import period_bounds
from sunstone.config import REPO_ROOT

PRICE_ROOT = REPO_ROOT / "data/local/pricing"
BINDINGS = REPO_ROOT / "src/sunstone/config/gcp_token_meters.json"
SOURCE_URL = "https://cloudbilling.googleapis.com/v1/services/{service}/skus"
ID = re.compile(r"[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2}")


def timestamp(value) -> datetime:
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Pricing and usage timestamps must include a timezone")
    return result.astimezone(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def token_bindings() -> dict:
    return json.loads(BINDINGS.read_text(encoding="utf-8"))


def requested_skus(project: str, period: str, source: Path | None = None) -> dict[str, set[str]]:
    """Use observed provider SKU identities, plus explicitly configured token meters."""
    start, end = period_bounds(period)
    paths = (
        [source]
        if source
        else list((REPO_ROOT / "data/local/billing-audits").glob("*/provider-focus.csv"))
        + list((REPO_ROOT / "data/local/usage-audits").glob("*/provider-focus.csv"))
    )
    paths = sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)
    selected: dict[str, set[str]] = {}
    for path in paths:
        found = False
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if (
                    row.get("SubAccountId") != project
                    or not start <= timestamp(row["BillingPeriodStart"]) < end
                ):
                    continue
                service, sku = row.get("x_ServiceId", ""), row.get("SkuId", "")
                if ID.fullmatch(service) and ID.fullmatch(sku):
                    selected.setdefault(service, set()).add(sku)
                    found = True
        if found:
            break  # One snapshot, not an accumulation of superseded line items.
    for binding in token_bindings().values():
        selected.setdefault(binding["service_id"], set()).update(
            [binding["input_sku"], binding["output_sku"]]
        )
    return selected


def monthly_windows(start: datetime, end: datetime):
    """The Catalog API requires each request to stay inside a Pacific month."""
    pacific = ZoneInfo("America/Los_Angeles")
    while start < end:
        local = start.astimezone(pacific)
        boundary = (
            local.replace(
                year=local.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0
            )
            if local.month == 12
            else local.replace(
                month=local.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0
            )
        )
        stop = min(end, boundary.astimezone(UTC))
        yield start, stop
        start = stop


def normalize(
    sku: dict, start: datetime, end: datetime, currency: str, catalog_id: str
) -> list[dict]:
    infos = sorted(sku.get("pricingInfo", []), key=lambda p: timestamp(p["effectiveTime"]))
    result = []
    for index, info in enumerate(infos):
        begins = max(start, timestamp(info["effectiveTime"]))
        ends = (
            min(end, timestamp(infos[index + 1]["effectiveTime"]))
            if index + 1 < len(infos)
            else end
        )
        if begins >= ends:
            continue
        expression = info["pricingExpression"]
        factor = Decimal(str(expression["baseUnitConversionFactor"]))
        if not factor.is_finite() or factor <= 0:
            raise ValueError(f"Invalid base-unit factor for {sku['skuId']}")
        tiers = []
        for tier in expression["tieredRates"]:
            money = tier["unitPrice"]
            if money["currencyCode"] != currency:
                raise ValueError("Provider returned a different price currency")
            price = Decimal(money.get("units", "0")) + Decimal(
                str(money.get("nanos", 0))
            ) / Decimal(1_000_000_000)
            threshold = Decimal(str(tier["startUsageAmount"]))
            if not price.is_finite() or price < 0 or not threshold.is_finite() or threshold < 0:
                raise ValueError("Invalid price or tier threshold")
            tiers.append({"start": str(threshold), "price": str(price)})
        result.append(
            {
                "price_version_id": hashlib.sha256(
                    f"{catalog_id}:{sku['skuId']}:{iso(begins)}:{iso(ends)}".encode()
                ).hexdigest(),
                "service_id": sku["name"].split("/")[1],
                "sku_id": sku["skuId"],
                "description": sku["description"],
                "service_name": sku.get("category", {}).get("serviceDisplayName"),
                "usage_type": sku.get("category", {}).get("usageType"),
                "regions": sku.get("serviceRegions", []),
                "currency": currency,
                "valid_from": iso(begins),
                "valid_to": iso(ends),
                "usage_unit": expression["usageUnit"],
                "base_unit": expression["baseUnit"],
                "factor": str(factor),
                "tiers": tiers,
                "aggregation": info.get("aggregationInfo", {}),
                "source": sku,
            }
        )
    return result


def retrieve(
    project: str,
    period: str,
    wanted: dict[str, set[str]],
    *,
    currency: str = "USD",
    session=None,
    now: datetime | None = None,
    max_pages: int = 50,
    emit=print,
) -> dict:
    start, end = period_bounds(period)
    # Avoid provider clock skew/future-time rejection; do not extrapolate prices beyond evidence.
    end = min(end, (now or datetime.now(UTC)).replace(microsecond=0) - timedelta(minutes=5))
    if start >= end or max_pages < 1 or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Choose a started month, ISO currency, and positive page limit")
    if not wanted or any(
        not ID.fullmatch(service) or any(not ID.fullmatch(sku) for sku in skus)
        for service, skus in wanted.items()
    ):
        raise ValueError("Expected valid GCP service and SKU IDs")
    owned = session is None
    if owned:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-billing.readonly"]
        )
        session = AuthorizedSession(credentials)
    catalog_id = str(uuid4())
    result = {
        "catalog_id": catalog_id,
        "project": project,
        "period": period,
        "currency": currency,
        "retrieved_at": (now or datetime.now(UTC)).isoformat(),
        "source_url": "https://cloudbilling.googleapis.com/v1/services/*/skus",
        "basis": "PUBLIC_LIST",
        "rates": [],
        "requests": [],
        "missing": [],
        "errors": [],
    }
    try:
        for service, needed in sorted(wanted.items()):
            for begins, ends in monthly_windows(start, end):
                found = set()
                params = {
                    "currencyCode": currency,
                    "startTime": iso(begins),
                    "endTime": iso(ends),
                    "pageSize": 5000,
                }
                try:
                    for _ in range(max_pages):
                        emit(f"Reading prices: {service} · {iso(begins)} to {iso(ends)}")
                        response = session.get(
                            SOURCE_URL.format(service=service), params=dict(params), timeout=60
                        )
                        payload = response.json()
                        result["requests"].append(
                            {
                                "service": service,
                                "params": dict(params),
                                "status": response.status_code,
                            }
                        )
                        if response.status_code != 200:
                            error_message = payload.get("error", {}).get(
                                "message", "Pricing request failed"
                            )
                            raise RuntimeError(f"HTTP {response.status_code}: {error_message}")
                        for sku in payload.get("skus", []):
                            if sku["skuId"] in needed:
                                result["rates"].extend(
                                    normalize(sku, begins, ends, currency, catalog_id)
                                )
                                if any(
                                    r["sku_id"] == sku["skuId"] and r["valid_from"] >= iso(begins)
                                    for r in result["rates"]
                                ):
                                    found.add(sku["skuId"])
                        token = payload.get("nextPageToken")
                        if found >= needed or not token:
                            break
                        params["pageToken"] = token
                    else:
                        raise RuntimeError(f"Price catalog page limit ({max_pages}) reached")
                except Exception as exc:  # noqa: BLE001 - recorded in the catalog errors; status is not COMPLETE
                    result["errors"].append(f"{service}: {exc}")
                for sku in sorted(needed - found):
                    result["missing"].append(
                        {"service": service, "sku": sku, "from": iso(begins), "to": iso(ends)}
                    )
    finally:
        if owned:
            session.close()
    result["status"] = "PARTIAL" if result["errors"] or result["missing"] else "COMPLETE"
    return result


def save_catalog(catalog: dict, root: Path = PRICE_ROOT) -> Path:
    folder = root / catalog["catalog_id"]
    folder.mkdir(parents=True, exist_ok=False)
    raw = (json.dumps(catalog, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    path = folder / "prices.json"
    (folder / "prices.sha256").write_text(hashlib.sha256(raw).hexdigest(), encoding="ascii")
    temporary = folder / "prices.tmp"
    temporary.write_bytes(raw)
    temporary.rename(path)  # The dashboard only discovers a complete, hash-backed file.
    return path


def store_catalog(conn, path: Path) -> int:
    if conn.autocommit:
        raise ValueError("Price storage requires a transaction")
    raw = path.read_bytes()
    catalog = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if path.with_name("prices.sha256").read_text().strip() != digest:
        raise ValueError("Price catalog SHA-256 mismatch")
    try:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (catalog["catalog_id"],)
        )
        existing = conn.execute(
            "SELECT source_sha256 FROM sunstone.price_catalog_batch WHERE catalog_id=%s",
            (catalog["catalog_id"],),
        ).fetchone()
        if existing and existing[0] != digest:
            raise ValueError("Catalog ID already belongs to different price evidence")
        conn.execute(
            """INSERT INTO sunstone.price_catalog_batch VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (catalog_id) DO NOTHING""",
            (
                catalog["catalog_id"],
                catalog["project"],
                catalog["currency"],
                catalog["period"],
                catalog["retrieved_at"],
                path.name,
                digest,
                raw.decode(),
            ),
        )
        from sunstone.bulk import bulk_upsert

        fields = [
            "price_version_id",
            "catalog_id",
            "service_id",
            "sku_id",
            "currency",
            "valid_from",
            "valid_to",
            "usage_unit",
            "base_unit",
            "base_unit_conversion_factor",
            "tiers",
            "source_payload",
        ]
        records = (
            {
                **{key: r[key] for key in fields if key in r},
                "catalog_id": catalog["catalog_id"],
                "base_unit_conversion_factor": r["factor"],
                "tiers": json.dumps(r["tiers"]),
                "source_payload": json.dumps(r),
            }
            for r in catalog["rates"]
        )
        bulk_upsert(conn, "unit_price_version", fields, records, id_column="price_version_id")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(catalog["rates"])


def load_catalog(
    project: str, period: str, currency: str = "USD", root: Path = PRICE_ROOT
) -> dict:
    """Local verified price evidence works for either dashboard usage source, without a DB dependency."""
    candidates = []
    for path in root.glob("*/prices.json"):
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Price catalog exceeds the 64 MiB dashboard limit")
        raw = path.read_bytes()
        catalog = json.loads(raw)
        if (catalog.get("project"), catalog.get("period"), catalog.get("currency")) == (
            project,
            period,
            currency,
        ):
            if (
                hashlib.sha256(raw).hexdigest()
                != path.with_name("prices.sha256").read_text().strip()
            ):
                raise ValueError("Price catalog SHA-256 mismatch")
            candidates.append(catalog)
    return max(candidates, key=lambda c: timestamp(c["retrieved_at"])) if candidates else {}


def read_catalog(project: str, period: str, currency: str = "USD") -> dict:
    """Read the price catalog independently of financial facts, without writes."""
    from sunstone.db import connection

    connect: Any = connection
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='15s'")
        if not conn.execute("SELECT to_regclass('sunstone.price_catalog_batch')").fetchone()[0]:
            return {}
        row = conn.execute(
            """SELECT source_payload,source_sha256 FROM sunstone.price_catalog_batch
            WHERE project_id=%s AND period=%s AND currency=%s ORDER BY retrieved_at DESC,catalog_id DESC LIMIT 1""",
            (project, period, currency),
        ).fetchone()
    if not row:
        return {}
    # save_catalog uses this canonical serialization; verify JSONB round-trip fidelity.
    raw = (json.dumps(row[0], sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    if hashlib.sha256(raw).hexdigest() != row[1]:
        raise ValueError("Stored price catalog SHA-256 mismatch")
    return row[0]
