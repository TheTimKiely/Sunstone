"""Versioned FOCUS input schemas; no provider-specific cost calculations.

This validates ingestion structure and scalar/JSON values. Provider accounting,
capability-dependent and cross-dataset conformance remains the responsibility
of the official FOCUS Validator and the data generator.

It also holds the rules for writing FOCUS values as CSV text, which both
provider downloads use and parse_value() reads back.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator

from .validation import ValidationReport

DATASETS = {
    "cost_and_usage": "fact_cost",
    "billing_period": "focus_billing_period",
    "contract_commitment": "focus_contract_commitment",
    "invoice_detail": "focus_invoice_detail",
}
GCP_NATIVE_PROFILE = "gcp-native-focus-1.2"
# Observed gaps in Google's native preview export. Keep absent source values
# unknown; do not invent an invoice issuer or service classification.
GCP_MISSING_COLUMNS = {"BillingAccountName", "InvoiceIssuerName", "ServiceCategory"}
AWS_NATIVE_PROFILE = "aws-native-focus-1.2"


@dataclass(frozen=True)
class NativeSourceProfile:
    """The known ways one provider's native FOCUS export departs from the specification.

    A profile lets a real provider export load while keeping its gaps visible: each gap is
    accepted only for the named columns, reported as a warning, and the provider's values are
    kept exactly as delivered. Nothing is filled in or dropped.
    """

    provider_name: str  # as the warnings name it, such as "Google" or "AWS"
    focus_version: str
    missing_mandatory_columns: frozenset[str]  # mandatory columns the export omits
    columns_that_may_be_blank: frozenset[str]  # non-nullable columns the export leaves empty
    accepts_lowercase_pricing_category: bool  # PricingCategory "standard"/"committed"


NATIVE_SOURCE_PROFILES = {
    GCP_NATIVE_PROFILE: NativeSourceProfile(
        provider_name="Google",
        focus_version="1.2",
        missing_mandatory_columns=frozenset(GCP_MISSING_COLUMNS),
        columns_that_may_be_blank=frozenset({"BillingAccountType", "PublisherName"}),
        accepts_lowercase_pricing_category=True,
    ),
    # Observed in the AWS Data Exports FOCUS 1.2 export delivered on 2026-11-24: every row
    # has an empty ServiceSubcategory, which FOCUS 1.2 does not allow. ServiceCategory and
    # ServiceName are present, so services can still be classified.
    AWS_NATIVE_PROFILE: NativeSourceProfile(
        provider_name="AWS",
        focus_version="1.2",
        missing_mandatory_columns=frozenset(),
        columns_that_may_be_blank=frozenset({"ServiceSubcategory"}),
        accepts_lowercase_pricing_category=False,
    ),
}
JSON_SCHEMAS = {
    "AllocatedMethodDetails": "allocatedmethoddetailsobjectschema",
    "CommitmentProgramEligibilityDetails": "commitmentprogrameligibilitydetailsobjectschema",
    "ContractApplied": "contractappliedobjectschema",
    "ContractCommitmentApplicability": "contractcommitmentapplicabilityobjectschema",
}


@cache
def catalog() -> dict[str, Any]:
    return json.loads(
        files("sunstone").joinpath("schemas/focus_catalog.json").read_text(encoding="utf-8")
    )


def columns(version: str, dataset: str = "cost_and_usage") -> dict[str, Any]:
    versions = catalog()["versions"]
    if version not in versions:
        raise ValueError(f"Unsupported FOCUS version {version!r}; choose {', '.join(versions)}")
    if dataset not in DATASETS or dataset not in versions[version]["datasets"]:
        raise ValueError(f"FOCUS {version} does not define dataset {dataset!r}")
    return versions[version]["datasets"][dataset]


def sql_column(name: str) -> str:
    # Retain the existing provider_name column for both sides of the 1.3 rename.
    if name == "ServiceProviderName":
        return "provider_name"
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def all_columns(dataset: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for definition in catalog()["versions"].values():
        result.update(definition["datasets"].get(dataset, {}))
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON numeric constant {value}")


def json_object(text: str) -> dict[str, Any]:
    result = json.loads(text, parse_float=Decimal, parse_constant=_reject_constant)
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result


def parse_value(value: str | None, definition: dict[str, Any]) -> Any:
    if value is None or value == "":
        return None
    kind = definition["type"]
    if kind == "Decimal":
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError("expected a finite decimal")
        return number
    if kind == "Date/Time":
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("expected a UTC timestamp with timezone")
        return timestamp
    if kind == "JSON":
        json_object(value)
        return value  # Send the original JSON text to PostgreSQL, without float conversion.
    return value


def read_focus_csv(data: bytes) -> tuple[list[str], list[dict[str, str]]]:
    # Provider JSON extensions can legitimately exceed csv's 128 KiB default.
    csv.field_size_limit(sys.maxsize)
    with io.StringIO(data.decode("utf-8-sig"), newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        return list(reader.fieldnames or []), list(reader)


def validate_focus_data(
    data: bytes,
    version: str,
    dataset: str = "cost_and_usage",
    target: str = "<memory>",
    *,
    source_profile: str | None = None,
) -> ValidationReport:
    definitions = columns(version, dataset)
    profile = None
    allowed_missing: frozenset[str] = frozenset()
    if source_profile is not None:
        profile = NATIVE_SOURCE_PROFILES.get(source_profile)
        if profile is None or version != profile.focus_version or dataset != "cost_and_usage":
            raise ValueError("Unsupported source profile for this FOCUS version/dataset")
        allowed_missing = profile.missing_mandatory_columns
    report = ValidationReport(domain=dataset, target=target)
    try:
        headers, rows = read_focus_csv(data)
    except (UnicodeError, csv.Error) as exc:
        report.errors.append(f"Invalid UTF-8 CSV: {exc}")
        return report
    if not headers or len(set(headers)) != len(headers):
        report.errors.append("CSV must have a header with unique column names")
    missing = {
        name for name, col in definitions.items() if col["feature_level"] == "Mandatory"
    } - set(headers)
    gaps = missing & allowed_missing
    if gaps:
        report.warnings.append(
            f"Native {profile.provider_name} FOCUS conformance gaps; preserved as unknown: "
            + ", ".join(sorted(gaps))
        )
    missing -= allowed_missing
    if missing:
        report.errors.append("Missing mandatory FOCUS columns: " + ", ".join(sorted(missing)))
    unknown = [
        name
        for name in headers
        if name not in definitions and not re.fullmatch(r"x_[A-Za-z0-9_]+", name)
    ]
    if unknown:
        report.errors.append(
            "Unknown FOCUS columns (custom columns require x_): " + ", ".join(unknown)
        )
    absent_recommended = [
        name
        for name, col in definitions.items()
        if col["feature_level"] == "Recommended" and name not in headers
    ]
    if absent_recommended:
        report.warnings.append("Recommended columns absent: " + ", ".join(absent_recommended))
    provider_value_gaps = set()
    schemas = catalog()["versions"][version]["json_schemas"]
    for index, row in enumerate(rows, 2):
        report.rows_checked += 1
        if None in row or any(value is None for value in row.values()):
            report.errors.append(f"row {index}: field count does not match header")
            continue
        parsed: dict[str, Any] = {}
        for name in headers:
            if name not in definitions:
                continue
            col = definitions[name]
            try:
                value = parse_value(row[name], col)
                parsed[name] = value
                if value is None:
                    if not col["nullable"]:
                        if profile is not None and name in profile.columns_that_may_be_blank:
                            provider_value_gaps.add(f"{name} is blank")
                        else:
                            raise ValueError("null is not allowed")
                    continue
                if col["type"] == "String" and (not value.strip() or value != value.strip()):
                    raise ValueError("expected a nonblank string without surrounding whitespace")
                if "allowed_values" in col and value not in col["allowed_values"]:
                    if (
                        profile is not None
                        and profile.accepts_lowercase_pricing_category
                        and name == "PricingCategory"
                        and value in {"standard", "committed"}
                    ):
                        provider_value_gaps.add("PricingCategory uses lowercase provider values")
                    else:
                        raise ValueError(f"expected one of {', '.join(col['allowed_values'])}")
                schema = schemas.get(JSON_SCHEMAS.get(name, ""))
                if schema:
                    error = next(
                        iter(Draft202012Validator(schema).iter_errors(json_object(value))), None
                    )
                    if error:
                        raise ValueError(error.message)
            except (ValueError, InvalidOperation) as exc:
                report.errors.append(f"row {index}: invalid {name}: {exc}")
        for prefix in (
            "ChargePeriod",
            "BillingPeriod",
            "ContractPeriod",
            "ContractCommitmentPeriod",
        ):
            start, end = parsed.get(prefix + "Start"), parsed.get(prefix + "End")
            if isinstance(start, datetime) and isinstance(end, datetime) and end < start:
                report.errors.append(f"row {index}: {prefix}End must not precede {prefix}Start")
    if provider_value_gaps:
        report.warnings.append(
            f"Native {profile.provider_name} FOCUS value conformance gaps; source values "
            "preserved: " + "; ".join(sorted(provider_value_gaps))
        )
    return report


# --- Writing FOCUS values as CSV text -----------------------------------------


def focus_csv_bytes(column_names: list[str], rows: Iterable[Any]) -> bytes:
    """Rows as UTF-8 CSV with a header line.

    Each value is looked up by column name, so both dicts and BigQuery rows work.
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(column_names)
    for row in rows:
        writer.writerow([focus_csv_text(row[name]) for name in column_names])
    return buffer.getvalue().encode("utf-8")


def focus_csv_text(value: Any) -> str:
    """One value as CSV text; an empty string means no value.

    Decimals and floats are written in plain notation (never 1E-7), timestamps
    in UTC as ISO 8601 ending in Z, and nested values (records, lists and
    maps such as Tags) as JSON.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)) or hasattr(value, "items"):
        return json.dumps(focus_json_value(value), ensure_ascii=False, allow_nan=False)
    if isinstance(value, float):
        return plain_decimal_text(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return utc_text(value)
    return str(value)


def focus_json_value(value: Any) -> Any:
    """A nested value ready for JSON: decimals and timestamps become text, so no precision is lost."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return utc_text(value)
    if hasattr(value, "items"):
        return {str(key): focus_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [focus_json_value(item) for item in value]
    return value


def plain_decimal_text(value: float) -> str:
    """A float in plain notation. repr() gives the shortest text that reads back as the same float."""
    number = Decimal(repr(value))
    if not number.is_finite():
        raise ValueError(f"expected a finite number, got {value!r}")
    return format(number, "f")


def utc_text(moment: datetime) -> str:
    """ISO 8601 in UTC, ending in Z. A time without a zone is taken to be UTC, as FOCUS requires."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
