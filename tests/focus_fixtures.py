"""Synthetic billing fixtures for isolated tests only; never load into user data."""

import csv
import io

from sunstone.focus_dataset import columns

# Independent list from the published 1.4 CostAndUsage dataset (65 columns).
FOCUS_14_COLUMNS = """
AllocatedMethodDetails AllocatedMethodId AllocatedResourceId AllocatedResourceName AllocatedTags
AvailabilityZone BilledCost BillingAccountId BillingAccountName BillingAccountType BillingCurrency
BillingPeriodEnd BillingPeriodStart CapacityReservationId CapacityReservationStatus ChargeCategory
ChargeClass ChargeDescription ChargeFrequency ChargePeriodEnd ChargePeriodStart
CommitmentDiscountCategory CommitmentDiscountId CommitmentDiscountName CommitmentDiscountQuantity
CommitmentDiscountStatus CommitmentDiscountType CommitmentDiscountUnit CommitmentProgramEligibilityDetails
ConsumedQuantity ConsumedUnit ContractApplied ContractedCost ContractedUnitPrice EffectiveCost
HostProviderName InvoiceDetailId InvoiceId InvoiceIssuerName ListCost ListUnitPrice PricingCategory
PricingCurrency PricingCurrencyContractedUnitPrice PricingCurrencyEffectiveCost PricingCurrencyListUnitPrice
PricingQuantity PricingUnit RegionId RegionName ResourceId ResourceName ResourceType ServiceCategory
ServiceName ServiceProviderName ServiceSubcategory SkuId SkuMeter SkuPriceDetails SkuPriceId SubAccountId
SubAccountName SubAccountType Tags
""".split()


def cost_row(version="1.4"):
    row = dict.fromkeys(FOCUS_14_COLUMNS, "fixture-value")
    row.update(
        {
            "AllocatedMethodDetails": '{"Elements":[{"AllocatedRatio":1}]}',
            "AllocatedTags": '{"team":"test"}',
            "Tags": '{"environment":"test","run_id":"run-1234"}',
            "BilledCost": "0.01234567890123456789",
            "EffectiveCost": "0.01000000000000000001",
            "ContractedCost": "0.01234567890123456789",
            "ListCost": "0.02000000000000000001",
            "BillingCurrency": "USD",
            "BillingAccountId": "test-account-01",
            "BillingAccountType": "Billing",
            "BillingPeriodStart": "2026-11-01T00:00:00Z",
            "BillingPeriodEnd": "2026-12-01T00:00:00Z",
            "ChargePeriodStart": "2026-11-12T12:00:00Z",
            "ChargePeriodEnd": "2026-11-12T13:00:00Z",
            "ChargeCategory": "Usage",
            "ChargeClass": "",
            "ChargeFrequency": "Usage-Based",
            "ChargeDescription": "Synthetic Gemini token charge for tests only",
            "CapacityReservationStatus": "Used",
            "CommitmentDiscountCategory": "Spend",
            "CommitmentDiscountQuantity": "1.12345678901234567890",
            "CommitmentDiscountStatus": "Used",
            "CommitmentProgramEligibilityDetails": '{"CommitmentPrograms":[{"ProgramType":"TestPlan"}]}',
            "ConsumedQuantity": "1000.12345678901234567890",
            "ConsumedUnit": "Tokens",
            "ContractApplied": (
                '{"Elements":[{"ContractId":"contract-1","ContractCommitmentId":"commit-1",'
                '"ContractCommitmentAppliedCost":0.01}]}'
            ),
            "ContractedUnitPrice": "0.00000000001234567890",
            "ListUnitPrice": "0.00002",
            "PricingCategory": "Standard",
            "PricingCurrency": "USD",
            "PricingCurrencyContractedUnitPrice": "0.00001",
            "PricingCurrencyEffectiveCost": "0.01000000000000000001",
            "PricingCurrencyListUnitPrice": "0.00002",
            "PricingQuantity": "1000.12345678901234567890",
            "PricingUnit": "Tokens",
            "ServiceProviderName": "Google Cloud",
            "HostProviderName": "Google Cloud",
            "ServiceCategory": "AI and Machine Learning",
            "ServiceSubcategory": "Generative AI",
            "ServiceName": "Vertex AI",
            "SkuId": "sku-test-input",
            "SkuMeter": "Input tokens",
            "SkuPriceDetails": '{"x_TestTier":"input"}',
            "SkuPriceId": "price-test-input",
            "SubAccountId": "project-test",
            "SubAccountType": "Project",
            "InvoiceId": "invoice-202611",
            "InvoiceDetailId": "invoice-line-1",
            "InvoiceIssuerName": "Google Cloud",
        }
    )
    if version < "1.3":
        row["ProviderName"] = row["ServiceProviderName"]
        row["PublisherName"] = "Google Cloud"
    return {name: row.get(name, "") for name in columns(version)}


def supplemental_row(dataset, version="1.4"):
    result = {}
    for name, col in columns(version, dataset).items():
        if col["nullable"]:
            result[name] = ""
        elif col["type"] == "Date/Time":
            result[name] = (
                "2026-12-01T00:00:00Z" if name.endswith("End") else "2026-11-01T00:00:00Z"
            )
        elif col["type"] == "Decimal":
            result[name] = "0.01234567890123456789"
        elif col["type"] == "JSON":
            result[name] = '{"IsGlobalScope":true}'
        else:
            result[name] = col.get("allowed_values", ["test-value"])[0]
    for name in ("BillingCurrency", "PricingCurrency", "PaymentCurrency"):
        if name in result:
            result[name] = "USD"
    return result


def csv_bytes(rows, headers=None):
    handle = io.StringIO(newline="")
    writer = csv.DictWriter(handle, fieldnames=headers or list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return handle.getvalue().encode("utf-8")


def write_csv(path, rows, headers=None):
    path.write_bytes(csv_bytes(rows, headers))
    return path
