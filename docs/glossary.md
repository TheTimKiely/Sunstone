# Glossary

FinOps and data terms used in Sunstone's code, logs, and docs, in plain English.
FOCUS column names are written exactly as the specification spells them (for
example `BilledCost`); Python code uses the same words in snake case
(`billed_cost`).

When code introduces a new FinOps term, add or update its entry here.

---

**Allocation**
Deciding which part of the organization a charge belongs to (here: a division,
project and use case), so spend can be shown and questioned per team. Sunstone
uses a charge's own tags first, then an allocation rule, and otherwise calls it
Untagged. View: `sunstone.v_cost_allocated`. Code: `cost_allocation.py`.

**Allocation coverage**
The share of spend that is allocated to a division, split into allocated by tag,
allocated by rule, and Untagged. A data-quality figure: spend by division can be
trusted only as far as spend is allocated. Shown on billed cost and on usage cost
before credits, because credits can cancel a month's billed cost. Code:
`metrics.allocation_coverage`; command: `sunstone allocation coverage`.

**Allocation rule**
A rule that attributes charges without tags, matching on FOCUS `ProviderName`,
`SubAccountId`, `ServiceName` and a pattern on `ResourceId`. The first matching
rule, lowest priority number first, decides. Rules are kept in
`src/sunstone/config/allocation_rules.toml` and loaded with
`sunstone allocation load-rules`. A fallback for tags, not a replacement: see
`docs/TAGGING_GUIDE.md`.

**AWS Data Exports**
The AWS Billing feature that writes billing data as files to an S3 bucket on a
schedule. Sunstone uses its FOCUS 1.2 export in Parquet format. AWS rewrites the
current month's files as charges accrue, so the same billing period can be
downloaded more than once. Settings: `[aws]` in `config.toml`. Code:
`billing/aws_focus.py`.

**BigQuery dry run**
A BigQuery request that checks a query and reports how many bytes it would scan,
without running it or charging for it. Sunstone runs one before every billing
download, logs the estimate, and refuses to continue if it is above
`maximum_bytes_billed`. Code: `billing/gcp_focus.py`.

**Billed cost (`BilledCost`)**
What appears on the invoice for a charge: the cost after discounts and credits,
counting an up-front purchase in full when it is billed rather than spreading
it over time. Answers "what will we pay?". One of four cost types; never label a
number just "cost".

**Billing currency (`BillingCurrency`)**
The currency a charge is billed in. Amounts in different currencies are never
added together; totals are kept per currency.

**Billing month status (Open, Awaiting invoice, Invoiced)**
How final a billing month's numbers are. **Open**: the billing period has not
ended, so charges are still arriving. **Awaiting invoice**: it has ended, but not
every charge has an `InvoiceId` yet. **Invoiced**: every charge has an
`InvoiceId`, so the provider has issued the invoice. Open and Awaiting invoice
numbers are provisional. Shown by `sunstone billing check`. Code:
`billing_status.py`.

**Billing period**
The month an invoice covers, written `YYYY-MM` in Sunstone (for example
`2026-11`). Billing data for the current month keeps changing until the month
closes, and can be restated after that. FOCUS columns: `BillingPeriodStart`,
`BillingPeriodEnd`.

**Charge category (`ChargeCategory`)**
What kind of charge a FOCUS row is: `Usage` (consuming resources, such as
tokens or storage), `Purchase`, `Tax`, `Credit` or `Adjustment`. The Billing
page's "Cost by charge category" table splits costs this way, and "Usage
before credits" shows only `Usage` rows.

**Charge period**
The time span a single charge applies to, such as one hour of usage. Start is
included, end is not. FOCUS columns: `ChargePeriodStart`, `ChargePeriodEnd`.

**CloudWatch metric**
A number AWS's monitoring service, Amazon CloudWatch, records over time, such as
Amazon Bedrock's `Invocations`, `InputTokenCount` and `OutputTokenCount` per model.
It is measured usage, available within minutes and separate from the bill, which
makes it an independent check of what AWS billed. `sunstone usage download aws`
reads hourly totals into `sunstone.provider_usage_metric`.

**Company seed**
The number the example company's randomness starts from. The first `sunstone example advance`
chooses it by simulating the whole history seed by seed until each value level appears in two
divisions, and keeps it in `data/raw/synthetic/company.json`. The same seed and simulation
version always produce the same weeks.

**Completeness**
Whether everything that should be in the data is there. `sunstone billing check`
tests it by comparing the rows and `BilledCost` in PostgreSQL with the file they
were loaded from, and lists days of the month with no charges. A completeness
test is also one of the assertions auditors make about financial data, and a
data quality characteristic in ISO/IEC 25012.

**Contracted cost (`ContractedCost`)**
The cost at prices negotiated with the provider, after negotiated discounts.
Answers "what does our contract say this costs?".

**Credit**
Money a provider gives back, such as free-tier or promotional credits. In FOCUS
a credit is its own row with `ChargeCategory` `Credit` and negative amounts, so
totals that include credits can be near zero while the usage underneath has a
real cost. Credits run out; usage before credits is what a workload will cost
afterwards. AWS records credits this way. Google Cloud records free-tier
discounts differently, as negative `Usage` rows, so its usage figures already
include them.

**Currentness**
How up to date data is: ISO/IEC 25012's name for what the FinOps Principles call
timely data. `sunstone billing check` shows how recent each month's charges are
(the latest `ChargePeriodEnd`), and whether a newer download, or a newer AWS
export in S3, has not been loaded yet.

**Data lineage**
The chain of steps that produced a piece of data. In Sunstone, a provenance
event's `inputs` lists the events it was produced from, so a prepared file can
be traced back to the exact files downloaded, and loaded rows back to the file
they came from.

**Download record**
The JSON file written last into each AWS download folder
(`..._download.json`). It lists every file downloaded, with its S3 key, ETag,
size, SHA-256 and row count. A download folder without one did not finish.

**Effective cost (`EffectiveCost`)**
The cost after discounts, with up-front commitments (such as a one-year Savings
Plan paid in advance) spread over the period they cover. Answers "what did this
usage really cost us?", and is the basis for comparing workloads fairly.

**ETag**
The tag S3 gives each stored file, based on its content. It changes when the
file is rewritten, so Sunstone compares ETags (and sizes) with the last download
record to tell whether a billing period has changed.

**Extension column (`x_`)**
A column a provider adds to its FOCUS export beyond the specification, named
with the prefix `x_` (for example AWS's `x_ServiceCode`). Sunstone keeps them.

**File generation (`file_generation` event)**
The provenance event for a file Sunstone made itself rather than downloaded: each week of the
example company. It records the company seed, the week, and the checksums of the simulation's
starting state and code, so the file can be traced to how it was made and made again.

**File load (`file_load` event)**
The step that copies a downloaded or prepared FOCUS file into PostgreSQL
(`sunstone billing load`, or `sunstone billing sync gcp --ingest`). Its
provenance event names the file and the table, and its `inputs` are the
earlier events that wrote that exact file. Its `sha256` equals the loaded
batch's `ingestion_batch.source_sha256`. Code: `provenance.record_file_load`.

**FOCUS (FinOps Open Cost and Usage Specification)**
The open standard for cloud billing data: common column names and meanings, so
AWS, Google Cloud, and others can be compared directly. It is Sunstone's domain
language.

**FOCUS version**
The edition of the FOCUS specification a file follows (1.0 to 1.4). Column names
and rules can change between versions, so every download records its version.
Google Cloud's export follows 1.2; Sunstone's AWS export uses 1.2.

**Google Cloud billing export to BigQuery**
The Google Cloud feature that writes billing data to a BigQuery table. Its FOCUS
version presents the data with FOCUS column names. Settings: `[gcp]` in
`config.toml`. Code: `billing/gcp_focus.py`.

**Invoice ID (`InvoiceId`)**
The provider's identifier for the invoice a charge appears on. FOCUS added it in
version 1.2. It is empty until the provider issues the invoice, which is how
`sunstone billing check` tells an invoiced month from one awaiting its invoice.

**List cost (`ListCost`)**
The cost at the provider's public, on-demand prices, before any discount.
Answers "what would this cost a customer with no deal?".

**Maximum bytes billed**
A cap on how many bytes a single BigQuery query may be billed for, because
BigQuery charges by the bytes a query scans (at least 10 MB for each table a
query reads). Setting: `maximum_bytes_billed` in `config.toml`, or
`--maximum-bytes-billed`.

**Momentum (weekly volume)**
The tendency of a busy week to follow a busy week. The simulation carries a small random term
from week to week (a first-order autoregressive term on the log of the volume), so weekly counts
drift rather than jump. Settings: `[weekly_volume]` in `company_simulation/parameters.toml`.

**Open work item (`in_progress`)**
A task started but not completed when the data was cut off at the end of the last simulated
week: no completion date, hours or quality yet. Its AI requests so far are in the usage log and
on the bill, as in a real work system's export of open tickets. It does not count as a unit of
work in the value calculations.

**Over-dispersion**
Real weekly counts vary more than a Poisson count with the same average would. The simulation
draws its counts from a gamma-Poisson (negative binomial) distribution, whose variance is the
mean plus the mean squared divided by a dispersion setting.

**Parquet**
A compressed, column-oriented file format for large tables. AWS Data Exports can
deliver it; Sunstone reads it with the pyarrow library.

**Prepared file**
A file derived from raw files, in the form the loader reads: for AWS, one CSV
per billing period under `data/prepared/aws/`, made by joining the Parquet
parts. Its metadata file records the row count and cost totals, which must
match the raw files.

**Provenance**
The record of where data came from, when it was retrieved, and what was done to
it, so any number can be traced back to its source.

**Provenance event**
One line in `data/provenance/events.jsonl` describing one step that retrieved or
changed data: an `api_request`, `file_download`, `file_load`, `transformation`,
or `calculation`. Code: `provenance.py`.

**Provenance run (run ID)**
All the provenance events from one command share a run ID, such as
`20261117T180529Z-1a2b3c4d`, so a run can be traced end to end. The run ID also
appears in the log.

**Raw file**
A file saved exactly as the provider delivered it, under `data/raw/<provider>/`,
with the provider, billing period, and download time in its name. Raw files are
never changed; any reshaping produces a new, prepared file.

**Reconciliation**
Checking that two records of the same money agree: here, that the `BilledCost`
loaded for a billing month matches what the provider's billing console or
invoice shows. `sunstone billing check` prints `BilledCost` per currency for that
comparison.

**Shared platform**
Cloud resources that serve the whole company rather than one division's work,
such as the billing exports and the FinOps tooling that reads them. Sunstone
allocates them to the division that runs them (Finance Operations) and marks them
as shared platform, so they can be shown apart from that division's own spend.

**Snapshot (complete-replacement snapshot)**
A file that holds all the charges for one scope, such as one source system's
billing month. Loading it replaces that scope's earlier rows rather than adding
to them, so reloading a month never duplicates charges.

**Snapshot key**
The name of a snapshot's scope within its source system. Sunstone uses
`billing-month:YYYY-MM` for both providers.

**Source system**
The name the loader records for where charges came from: `aws-focus:<bucket>/<export_name>`
or `gcp-focus:<table>:project=<project>`. It must stay the same between
downloads, because the source system and snapshot key together decide which
earlier rows a load replaces.

**Sub-account (`SubAccountId`)**
The account a charge belongs to below the billing account: an AWS member
account, or a Google Cloud project.

**Synthetic data (the example company)**
Data made by a program rather than recorded from real activity. Sunstone's example company has
no real business systems, so its operations and cloud bill are simulated one week at a time
(`src/sunstone/company_simulation/`), from rules whose sources are written down: own data,
published benchmarks, or assumptions. See `docs/weekly_synthetic_data_plan.md`.

**Tags (`Tags`)**
Key-value labels attached to cloud resources, such as `team: ai-platform`.
FinOps uses them to attribute cost to teams and projects. In FOCUS, `Tags` holds
them as a JSON object.

**Token**
The unit an AI language model reads and writes in: a word or part of a word.
Bedrock bills input tokens (what is sent to the model) and output tokens (what it
writes) at different prices. The AWS FOCUS export meters them in `ConsumedQuantity`
with `ConsumedUnit` `1000 Tokens`; CloudWatch counts single tokens.

**Untagged**
A charge with no division tag and no matching allocation rule. Sunstone keeps it
and shows it as Untagged, never spreading it over divisions, so the gap stays
visible in allocation coverage.

**Value level**
How a use case's headline value compares with its AI cost, per dollar of AI cost: great (3 or
more), medium (1 to 3), low (0 to 1) or negative (below 0). No use case is assigned a level; the
company seed is chosen so each level appears in at least two divisions.

**Warm-up (burn-in)**
The weeks a simulation runs before its first day of data, so it starts from a realistic state:
open deals, open tickets, customers part-way through their year. The example company's
simulation starts eight weeks before 1 November 2025; those weeks are left out of the data
except what they carry into it.

**Work pattern**
When a kind of work happens: weights for each day of the week and hour of the day, how much a
public holiday quietens it, and how much busier the month-end close makes it. For example,
support tickets peak Tuesday to Thursday mornings and some arrive at night and at weekends.
Settings and their sources: `[work_patterns]` in `company_simulation/parameters.toml`.
