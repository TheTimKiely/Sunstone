# FOCUS column guide for Sunstone

FOCUS (the FinOps Open Cost and Usage Specification) is the common billing format that AWS and Google Cloud can both export. Each row is one charge: a slice of cost for one service, resource and SKU over one charge period (usually an hour or a day).

## Which cost column to use

| Column | What it means | Use it for |
| --- | --- | --- |
| EffectiveCost | Cost after discounts, with up-front commitment purchases (Savings Plans, reservations, committed use) spread evenly across the hours they cover | Trends, unit costs, anomaly detection, "what did this really cost" |
| BilledCost | Exactly what appears on the invoice for this row; an up-front commitment purchase shows here in full on the day it was bought | Matching the invoice, cash view |
| ListCost | Cost at the public list price, before any discount | Measuring how much discounts save |
| ContractedCost | Cost at your negotiated rates, before commitment discounts are applied | Checking negotiated pricing |

Do not add BilledCost and EffectiveCost together, and do not mix them in one trend line.

## When

| Column | What it means |
| --- | --- |
| ChargePeriodStart | Start of the period the charge covers. Inclusive. Use this for daily trends: `CAST(ChargePeriodStart AS DATE)` |
| ChargePeriodEnd | End of the charge period. Exclusive: a charge for 1 March ends at 2 March 00:00 |
| BillingPeriodStart, BillingPeriodEnd | The invoice month the charge belongs to. Use for monthly invoice totals |

## Who and what

| Column | What it means |
| --- | --- |
| ProviderName | Company that provides the service, such as AWS or Google Cloud. Used in FOCUS 1.0 to 1.2; deprecated in 1.3 and removed in 1.4 |
| ServiceProviderName | Replaces ProviderName from FOCUS 1.3 onward. Sunstone tools accept either |
| ServiceName | Product name as the provider labels it, such as Amazon EC2, Amazon Bedrock, Compute Engine, Vertex AI |
| ServiceCategory | Broad group across providers: Compute, Storage, Databases, AI and Machine Learning, and so on |
| BillingAccountId, BillingAccountName | The account that pays the bill (AWS management account, Google Cloud billing account) |
| SubAccountId, SubAccountName | The account or project where the usage happened (AWS account, Google Cloud project) |
| ResourceId, ResourceName, ResourceType | The individual resource, such as one virtual machine or bucket. Often empty for charges not tied to one resource |
| RegionId, RegionName | Where the usage ran, such as us-east-1 |
| SkuId, SkuPriceId | The provider's price-list item for this charge |
| ChargeCategory | Usage, Purchase (such as a commitment bought up front), Tax, Credit or Adjustment |
| ChargeDescription | Provider's own text describing the charge |
| Tags | Key-value labels such as owner, team or ai_use_case. Untagged spend is what phase 4 classifies |

## Quantities

| Column | What it means |
| --- | --- |
| ConsumedQuantity, ConsumedUnit | How much was used, in the provider's measure (hours, GB-months, tokens). Use with EffectiveCost for unit costs |
| PricingQuantity, PricingUnit | Quantity in the unit the price is quoted in. Can differ from the consumed quantity |
| BillingCurrency | Currency of the cost columns |

## Pitfalls

- Columns that start with `x_` are provider-specific extras, not part of FOCUS. They differ between AWS and Google Cloud.
- A day's cost changes for a few days after the day ends while the provider finalizes usage. Treat the last two or three days as provisional.
- Credits and refunds are negative rows. Filter `ChargeCategory = 'Usage'` to look at consumption alone.
- Synthetic test rows should be marked so they can be excluded from real-spend reports. The sample database marks them with the tag `synthetic = true` and an `x_DataOrigin` column.
