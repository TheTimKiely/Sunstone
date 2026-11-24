# Tagging guide: putting the division on the bill

Sunstone shows spend by division. A charge gets its division in one of three ways
(see `sunstone.v_cost_allocated`):

1. **Its own tags**, written on the resource and carried into the bill. Best: the
   provider's data says where the cost belongs.
2. **An allocation rule** in `src/sunstone/config/allocation_rules.toml`, for a
   charge without tags. A fallback: someone has to keep the rules up to date.
3. **Untagged**, when neither applies. Kept and shown, never spread over divisions.

`sunstone allocation coverage --from 2026-11 --to 2026-11` shows how much spend
falls in each. The aim is for tags to cover nearly everything, with rules only for
what cannot carry a tag.

## The tags

Use these keys, with values exactly as they appear in the database
(`sunstone.dim_division`, `dim_project`, `dim_use_case`):

| Key | Value | Example |
|---|---|---|
| `division` | the division ID | `DIV-SUPPORT` |
| `project` | the project ID | `PRJ-SUPPORT-01` |
| `use_case` | the use case ID, when the resource serves one | `UC-SUPPORT-01` |

Lowercase keys, so the same tags work on AWS and Google Cloud (Google Cloud label
keys must be lowercase). Google Cloud label values must be lowercase too, so write
the IDs in lowercase there (`div-support`); the view reads tag values in upper
case, so `div-support` and `DIV-SUPPORT` mean the same division.

## What to tag now

| Resource | `division` | `project` | `use_case` |
|---|---|---|---|
| AWS Lambda `customer-email-processor`, its log group, SNS `customer-email-events`, API Gateway `002fibh7cg` | `DIV-SUPPORT` | `PRJ-SUPPORT-01` | `UC-SUPPORT-01` |
| Google Cloud bucket `finops-bf733dab-gcp`, topic `finops-bf733dab`, Vertex AI requests | `div-support` | `prj-support-01` | `uc-support-03` |
| AWS S3 bucket `usage-billing-focus-export`, Glue, Secrets Manager, KMS key | `DIV-FINOPS` | | |
| Google Cloud BigQuery dataset `finops_billing_bf733dab` | `div-finops` | | |

Some charges cannot carry tags at all (AWS Data Transfer, CloudShell, Google Cloud
Networking and Logging at project level). They stay with rules, or stay Untagged.

## Making tags reach the bill

**AWS.** Tags on a resource do not appear in billing data until they are activated
as cost allocation tags:

1. Tag the resources (console, `aws resourcegroupstaggingapi tag-resources`, or in
   the Lambda and SNS settings).
2. Billing and Cost Management, then Cost allocation tags: find `division`,
   `project` and `use_case` under user-defined tags (they show up up to 24 hours
   after first use) and activate them.
3. Activated tags appear in the FOCUS export's `Tags` column from then on. AWS
   does not add them to charges from before activation.

**Google Cloud.** Labels on resources reach the billing export without an
activation step:

1. Label the bucket and topic (`gcloud storage buckets update --update-labels`,
   `gcloud pubsub topics update --update-labels`).
2. For Vertex AI, send labels in the request body, as the triage workload already
   does with `run_id`; add `division`, `project` and `use_case` the same way.
3. Labels appear in the export's labels, and so in `Tags`, for usage after they
   are set.

## After tagging

Download and load the month again (`sunstone billing download aws`, `... gcp`),
then run `sunstone allocation coverage`. Allocated-by-tag should grow, and the
matching rules stop being used for new charges. Keep the rules for older charges,
or end them with `valid_to` set to the first day the tags were in place.
