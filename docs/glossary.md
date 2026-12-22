# Glossary

FinOps and data terms used in Sunstone's code, logs, and docs, in plain English.
FOCUS column names are written exactly as the specification spells them (for
example `BilledCost`); Python code uses the same words in snake case
(`billed_cost`).

When code introduces a new FinOps term, add or update its entry here.

---

**AI seat split**
How the monthly charge for a person's AI assistant seat is shared between the use cases of
their team. Every answer splits it by the person's AI requests for each use case that month;
where request counts are missing, it is split equally, and labelled so. The dashboard's How we
worked this out page shows the equal split beside it for comparison. Code:
`value_calculations.seat_costs`.

**AI spend**
The billed cost (`BilledCost`) of AI seats and AI model usage, such as Amazon Bedrock, Vertex AI
and the AI assistants' seats: the AI vendors' bills. It is the first two cost categories of the
total cost of AI, not the whole of it, and it is the key for spreading shared costs between use
cases. The list of services that count as AI is in `src/sunstone/ai_services.py`.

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

**Capture rate**
Value captured divided by value created, for a team over the AI period: how much of what AI
produced shows up in the budget. There is no rate when nothing was created (zero or less), or
when the team has no overtime, contractor or headcount data. It can be negative: spending rose
although AI saved time. Estimated, like value captured. Code:
`metric_core.value_capture.capture_rate`.

**Cash saved**
The dashboard's question 4: a team's overtime and contractor spend below its average month
before AI, plus planned hires that were not needed (a month of the hire's annual cost for each
month). It is by team, because each team has one overtime and contractor budget that all its
use cases share. It shows what happened to spending, not that AI caused it: busy seasons and
people leaving move overtime too. Code: `value_calculations.cash_saved`.

**Charge category (`ChargeCategory`)**
What kind of charge a FOCUS row is: `Usage` (consuming resources, such as
tokens or storage), `Purchase`, `Tax`, `Credit` or `Adjustment`. The Billing
page's "Cost by charge category" table splits costs this way, and "Usage
before credits" shows only `Usage` rows.

**Charge period**
The time span a single charge applies to, such as one hour of usage. Start is
included, end is not. FOCUS columns: `ChargePeriodStart`, `ChargePeriodEnd`.

**Cloud services that support AI**
Cloud charges for an AI use case that are not AI services themselves: the function that calls
the model, and the storage, search index, queues and logs around it. A charge counts when its
own `use_case` tag, or an allocation rule, names a use case. A cost category of the total cost
of AI, in billed cost. The FinOps Foundation calls these shared or use-case infrastructure.
Code: `total_cost_of_ai.charges_supporting_ai`.

**CloudWatch metric**
A number AWS's monitoring service, Amazon CloudWatch, records over time, such as
Amazon Bedrock's `Invocations`, `InputTokenCount` and `OutputTokenCount` per model.
It is measured usage, available within minutes and separate from the bill, which
makes it an independent check of what AWS billed. `sunstone usage download aws`
reads hourly totals into `sunstone.provider_usage_metric`.

**Company seed**
The number the example company's randomness starts from. The first `sunstone example advance`
chooses it by simulating the whole history seed by seed until at least two use cases pay for
themselves and two cost more than they save, each pair in different divisions (the verdict
rule), and keeps it in `data/raw/synthetic/company.json` with the rule it was chosen by. The
existing company's seed was chosen by an earlier rule, levels of return per dollar of AI cost,
which the dashboard no longer uses; it meets the verdict rule too. The same seed and simulation
version always produce the same weeks.

**Comparison group (holdout)**
The same kind of work, in the same months, done without AI. In the example company about one
task in five of each kind is held out from AI at random (Customer Support holds out whole
customers, and each sales tool half of the deals), so the two groups differ only in AI. Every
use case is measured against its own comparison group. In the data: `assignment_group`
`holdout`, against `ai_supported`.

**Completeness**
Whether everything that should be in the data is there. `sunstone billing check`
tests it by comparing the rows and `BilledCost` in PostgreSQL with the file they
were loaded from, and lists days of the month with no charges. A completeness
test is also one of the assertions auditors make about financial data, and a
data quality characteristic in ISO/IEC 25012.

**Contract commitment (`ContractCommitmentCategory`)**
A promise in a contract to spend at least an amount of money (`Spend`) or to use at least a
quantity, such as 10 seats (`Usage`), over a period. Spend that falls short is often still
billed, so a commitment sets a floor on what can be saved. FOCUS columns:
`ContractCommitmentCost`, `ContractCommitmentQuantity`, `ContractCommitmentUnit`,
`ContractCommitmentPeriodStart`, `ContractCommitmentPeriodEnd`; table:
`sunstone.focus_contract_commitment`. Contract extraction does not read commitments yet.

**Contract, approved**
A contract whose facts a person has checked and approved on the dashboard's Contracts page. Only
approved facts have rows in `sunstone.contract_price`. Until then they are a draft. Code:
`stored_contracts.py`; guide: `docs/DASHBOARD.md`, "Contracts".

**Contract extraction (contract ontology)**
The contract period, billing terms and price per service of a vendor contract packet, read by
an AI model and accepted only when they obey the contract ontology and every quote is on
the page it names. Command: `sunstone contract
extract`; code: `contract_ontology.py`, `contract_extraction.py`; guide:
`docs/CONTRACT_EXTRACTION.md`.

**Contract line (`contract_line`)**
One thing a contract prices, such as large-model output tokens. It keeps its ID when its price
changes, so its old and new prices stay together. When an amendment uses a new name, a person says
whether it is the same line. Table: `sunstone.contract_line`; prices: `sunstone.contract_price`.

**Contracted cost (`ContractedCost`)**
The cost at prices negotiated with the provider, after negotiated discounts.
Answers "what does our contract say this costs?".

**Contracted unit price (`ContractedUnitPrice`) and list unit price (`ListUnitPrice`)**
The price of one pricing unit (one seat, one million tokens): contracted is what this customer
pays under its contract, list is the public price before any discount. The difference between
them is the negotiated discount. A contract's "$12,000 a year for 100 users" is a total price;
Sunstone divides it to get the unit price, never the model. Code:
`contract_ontology.PriceTerm.unit_price`.

**Cost category**
What a part of the total cost of AI paid for. There are six: AI seats, AI model usage and cloud
services that support AI (billed cost), and three kinds of staff time on AI (staff cost).
Each amount belongs to exactly one category, and each category has one cost type. Not the same
as a cost type, nor as FOCUS's `ChargeCategory`. Code: `total_cost_of_ai.COST_CATEGORIES`.

**Cost per fully correct extraction**
The calculated cost of every contract extraction in an evaluation run, refused and failed ones
included, divided by the number with every field correct. Not available when none is fully
correct or when a cost is unknown. Never a billed amount. Code:
`contract_accuracy.cost_per_fully_correct_extraction_usd`.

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

**Daily cost by service**
Billed cost and effective cost per UTC day, provider and ServiceName. The daily series is
where cost anomalies show: a jump in one service on one day is plain here long before it
moves a monthly total. Effective cost is the better basis for spotting a change in usage,
because billed cost shows an up-front commitment purchase in full on the day it was bought.
Code: `metrics.daily_cost_by_service`; MCP tool: `daily_cost_by_service`.

**Data lineage**
The chain of steps that produced a piece of data. In Sunstone, a provenance
event's `inputs` lists the events it was produced from, so a prepared file can
be traced back to the exact files downloaded, and loaded rows back to the file
they came from.

**Data snapshot**
Which version of the loaded data an answer was computed from: a short hash of how many loads
of each kind of data there are, when each was last loaded, and the provenance log's size. Any
new load changes it. It is part of every result ID, so `trace_result` can say whether data has
been loaded since an answer was given. Code: `data_access.data_snapshot`.

**Download record**
The JSON file written last into each AWS download folder
(`..._download.json`). It lists every file downloaded, with its S3 key, ETag,
size, SHA-256 and row count. A download folder without one did not finish.

**Effect on sales and renewals**
The dashboard's question 5: the extra customers renewed with AI support, and the extra deals
won with AI tools, each beyond what the comparison group's rate predicts, with a year of their
margin. It is reported by outcome and never added to the savings, because sales and renewals
have many causes. Code: `value_calculations.effect_on_renewals` and `effect_on_deals`.

**Effective cost (`EffectiveCost`)**
The cost after discounts, with up-front commitments (such as a one-year Savings
Plan paid in advance) spread over the period they cover. Answers "what did this
usage really cost us?", and is the basis for comparing workloads fairly.

**ETag**
The tag S3 gives each stored file, based on its content. It changes when the
file is rewritten, so Sunstone compares ETags (and sizes) with the last download
record to tell whether a billing period has changed.

**Evidence grade (measured, estimated, assumed)**
How firmly a value figure is known. Measured: compared with the comparison group (holdout) in
the same months, with the sample sizes. Estimated: compared only with the months before AI, or
modelled from stated inputs. Assumed: a stated assumption with nothing measured yet. Every
value figure carries one; a result's grade is its weakest figure's.

**Evidence quote**
The exact words in a contract that a fact was read from, with the document and page. Every
extracted contract fact has at least one, and `sunstone contract extract` checks that each is
really on that page. A quote shows the words exist, not that they were read correctly; a
person reviews the two side by side. Code: `contract_ontology.EvidenceQuote`.

**Exploratory answer**
An answer an AI assistant worked out with SQL it wrote itself, through the MCP server's
`run_read_only_query` tool. It is a lead for a person to check, not a figure to act on:
figures to act on come from the tested definitions in `metrics.py`. Every exploratory answer
must show its SQL, the rows it left out, and the records behind each figure. See
`docs/MCP_SERVER.md`, "Controls".

**Extension column (`x_`)**
A column a provider adds to its FOCUS export beyond the specification, named
with the prefix `x_` (for example AWS's `x_ServiceCode`). Sunstone keeps them.

**Field accuracy**
How much of a contract an AI model reads correctly: correct fields divided by all fields
(correct, wrong, missing and extra). A name or unit is correct when it means the reviewed one,
whatever its words. The report calls it Fields correct. Metric: `contract_field_accuracy`; code:
`contract_accuracy.field_accuracy`.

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

**Finding (finding ontology)**
An answer to one question from Sunstone's data, written by an AI model and accepted only when
it obeys the finding ontology: every number names its unit, record count, evidence class and
the query it came from; money names its cost type and currency; an effect is claimed only
from groups assigned at random; and a group under 30 records is "too few to tell". An
ontology is the set of things in a domain, their allowed values and the rules they obey.
Code: `finding_ontology.py`, `finding_client.py`; command: `sunstone finding ask`; guide:
`docs/FINDINGS.md`.

**FOCUS (FinOps Open Cost and Usage Specification)**
The open standard for cloud billing data: common column names and meanings, so
AWS, Google Cloud, and others can be compared directly. It is Sunstone's domain
language.

**FOCUS version**
The edition of the FOCUS specification a file follows (1.0 to 1.4). Column names
and rules can change between versions, so every download records its version.
Google Cloud's export follows 1.2; Sunstone's AWS export uses 1.2.

**Fully correct**
A contract extraction with every field correct. One wrong, missing or extra field is enough to
make it not fully correct. Code: `contract_accuracy.MeasuredExtraction.is_fully_correct`.

**Google Cloud billing export to BigQuery**
The Google Cloud feature that writes billing data to a BigQuery table. Its FOCUS
version presents the data with FOCUS column names. Settings: `[gcp]` in
`config.toml`. Code: `billing/gcp_focus.py`.

**Hours saved**
Hours per piece of work in the comparison group, minus hours per piece with AI, times the
pieces of work done with AI. Redoing counts against the piece of work it fixes. Below zero, the
work took longer with AI. Code: `value_calculations.use_case_savings`.

**How sure (clear, likely, too early to tell)**
How often an answer holds when its comparison is re-run (see Re-run). Clear: at least 19 in 20
re-runs fall on the same side of zero as the answer from our data. Likely: at least 3 in 4.
Otherwise it is too early to tell. Code: `value_calculations.how_sure`.

**Invoice ID (`InvoiceId`)**
The provider's identifier for the invoice a charge appears on. FOCUS added it in
version 1.2. It is empty until the provider issues the invoice, which is how
`sunstone billing check` tells an invoiced month from one awaiting its invoice.

**Lift**
A measure per piece of work with AI minus the same measure without AI (the comparison group),
such as hands-on hours per ticket. For hours and staff cost a negative lift is good: AI work
took less. The range beside it holds the middle 9 in 10 re-runs. Code:
`metric_core.holdout_comparison.compare_to_holdout`.

**List cost (`ListCost`)**
The cost at the provider's public, on-demand prices, before any discount.
Answers "what would this cost a customer with no deal?".

**Maximum bytes billed**
A cap on how many bytes a single BigQuery query may be billed for, because
BigQuery charges by the bytes a query scans (at least 10 MB for each table a
query reads). Setting: `maximum_bytes_billed` in `config.toml`, or
`--maximum-bytes-billed`.

**MCP (Model Context Protocol)**
The open standard for connecting AI assistants, such as the Claude desktop app, to tools and
data. An MCP server offers resources (material the app can attach to a conversation), tools
(actions the model chooses to call) and prompts (request templates the user picks). Sunstone's
server lets an assistant read the billing data and metrics, never change them. Code:
`mcp_server.py`; command: `sunstone mcp serve`; setup: `docs/MCP_SERVER.md`.

**Momentum (weekly volume)**
The tendency of a busy week to follow a busy week. The simulation carries a small random term
from week to week (a first-order autoregressive term on the log of the volume), so weekly counts
drift rather than jump. Settings: `[weekly_volume]` in `company_simulation/parameters.toml`.

**Not tied to a use case**
Shared costs of AI that could not be spread between use cases, because the months shown have no
AI spend to spread them by. They stay in a row of their own, so the use cases and teams still
add up to the total cost of AI. The example company has none: its training starts with its AI
use.

**Ontology**
The things in a domain, their properties, how they relate, their allowed values and the rules
they obey, written down so software can check them. Sunstone's are written as Pydantic models:
the finding ontology (`finding_ontology.py`) for answers from its data, and the contract
ontology (`contract_ontology.py`) for facts from contracts. Their JSON Schema constrains what
the Claude API returns.

**Open work item (`in_progress`)**
A task started but not completed when the data was cut off at the end of the last simulated
week: no completion date, hours or quality yet. Its AI requests so far are in the usage log and
on the bill, as in a real work system's export of open tickets. It is not yet a piece of work:
it has no month and no hours so far, but its AI usage counts in its use case's AI spend.

**Other savings**
Money a use case saves directly, apart from staff time, against its comparison group: payment
errors caught (invoice and expense checking), and rework avoided by catching defects in code
review, at the team's average hourly cost. The other use cases have none. In the use case
catalog: `other_savings` (`payment_errors_caught`, `rework_avoided` or `none`).

**Over-dispersion**
Real weekly counts vary more than a Poisson count with the same average would. The simulation
draws its counts from a gamma-Poisson (negative binomial) distribution, whose variance is the
mean plus the mean squared divided by a dispersion setting.

**Parquet**
A compressed, column-oriented file format for large tables. AWS Data Exports can
deliver it; Sunstone reads it with the pyarrow library.

**Piece of work**
One finished task that met the quality bar: a ticket resolved, a proposal sent, an invoice
checked. Work that was abandoned or not good enough is not a piece of work, but its hours still
count, and redoing is part of the piece of work it fixes. The code calls it a unit
(`unit_task_id`, `is_unit`).

**Prepared file**
A file derived from raw files, in the form the loader reads: for AWS, one CSV
per billing period under `data/prepared/aws/`, made by joining the Parquet
parts. Its metadata file records the row count and cost totals, which must
match the raw files.

**Price basis (unit price or total price)**
What one amount in a contract pays for. A unit price is for one pricing unit ("$40 per user per
month"); a total price covers a whole quantity ("$12,000 a year for 100 users"). Reading a total
price as a unit price is the most common way to misread a contract. Code:
`contract_ontology.PriceBasis`.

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

**Range**
The middle 9 in 10 re-runs of an answer (the 5th to the 95th percentile): how far it could move
if the work, customers or deals had come out a little differently. Code:
`value_calculations.range_of_reruns`.

**Raw file**
A file saved exactly as the provider delivered it, under `data/raw/<provider>/`,
with the provider, billing period, and download time in its name. Raw files are
never changed; any reshaping produces a new, prepared file.

**Re-run (bootstrap)**
Working an answer out again on data drawn at random, with replacement, from the data we have:
as many pieces of work (or customers, or deals) in each group, some drawn twice and some not at
all. The dashboard re-runs each comparison 2,000 times, from a fixed seed, so the results are
the same every time. How often the re-runs agree gives how sure, and their spread the range.
Code: `value_calculations.resampled_means`.

**Read-only role**
A PostgreSQL login that may only read Sunstone's tables. The MCP server's
`run_read_only_query` tool runs SQL that an AI model wrote, so it connects as this role
(`SUNSTONE_MCP_DATABASE_URL`) rather than as the owner of the tables (`DATABASE_URL`), and
refuses any role that could change data. Code: `read_only_query.py`.

**Realized and projected value**
Realized value has already happened in the period, such as staff time saved or margin on deals
already won. Projected value is expected later, such as a year of margin from customers who
renewed. Sunstone shows them side by side and never adds them together.

**Reconciliation**
Checking that two records of the same money agree: here, that the `BilledCost`
loaded for a billing month matches what the provider's billing console or
invoice shows. `sunstone billing check` prints `BilledCost` per currency for that
comparison.

**Refusal rate**
The share of scored contract extractions that Sunstone refused, because the model's answer still
broke a rule after the last attempt. A model that declines to answer is counted separately, under
Cut off or declined. The report shows the two counts, such as 1 of 3. Code:
`evaluation_run.RunSummary.refusal_rate`.

**Result ID**
The ID on every answer from the MCP server: the tool, its inputs with periods resolved to dates
and names to IDs, and the data snapshot, plus a check. The same question on the same data
always gets the same ID, so `trace_result` can rebuild where the answer came from without
anything being stored. Code: `services.result_ids`.

**Reviewed answer**
The correct facts for one contract, which a model's answer is scored against. A model may draft
it, but it counts only after a person has checked it, corrected it and marked it as reviewed. It
is never changed so that a model's answer passes. The draft and its model: `answer_draft.json`.
File: `expected_extraction.json` in the contract's folder in `evals/contract_extraction/`.

**Savings minus the total cost of AI**
The dashboard's question 3, for each use case since AI started: staff time saved plus other
savings, minus the use case's total cost of AI. Above zero, the use case pays for itself; with
how sure, it gives the verdict. Until 6 December 2026 it subtracted AI spend only, and was
called savings minus AI cost. Code: `value_calculations.use_case_savings`, in the column
`savings_minus_ai_cost_usd`.

**Shared costs**
The parts of the total cost of AI that serve every use case rather than one: staff time on
training and on looking after the AI tools, and supporting cloud services with no use case.
Each use case takes a share by its share of AI spend, so a use case with a tenth of the AI
vendor's bill takes a tenth of the shared costs. This is close to the FinOps Foundation's
method, which builds shared costs into a rate per unit of AI use. Code:
`total_cost_of_ai.cost_by_use_case`.

**Shared outcome**
An outcome fed by more than one use case, shared between them so the shares add up to the
whole. Extra renewals are shared equally between the two Support use cases, which serve the
same customers. Extra deals won are shared between the three sales tools by Shapley values: in
each combination of tools, each tool's added win rate, averaged over every order in which the
tools could be switched on. Code: `value_calculations.how_outcomes_are_shared`.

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

**Staff cost**
Hours times the hourly cost (pay, benefits and overhead) of the person who worked them. A cost
type, like billed cost, but from timesheets, Jira and payroll rather than a bill. Staff time on
AI and staff time saved are both staff cost, valued the same way.

**Staff time on AI**
Hours people spend to have AI, apart from working with it: training (the AI training time code
on timesheets), looking after the AI tools (the Looking after the AI tools time code), and
building and looking after each use case (Jira issues that name the use case). Three cost
categories of the total cost of AI, in staff cost. Time spent working with AI is left out,
because the hours saved already subtract it. Code: `total_cost_of_ai.staff_cost_of_ai`.

**Staff time saved**
Hours saved in dollars, at the hourly cost (pay, benefits and overhead) of each person who did
the work, so redoing by a more expensive colleague costs more. Code:
`value_calculations.use_case_savings`.

**Structured outputs**
A Claude API feature: the request carries a JSON Schema, and the reply is JSON of that shape,
with the same fields, types and allowed values. Rules that link fields together cannot be
written in the schema, so Sunstone checks them when the reply arrives and sends any problem
back. Code: `structured_answers.py`.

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

**Total cost of AI**
Everything the company pays to have AI: AI seats and AI model usage (AI spend), cloud services
that support AI, and staff time on AI. The FinOps Foundation's term
([Total Cost of AI](https://www.finops.org/wg/total-cost-of-ai-tca/)); it says people's time is
the largest and least visible part. It mixes two cost types, billed cost and staff cost, and
the dashboard always says which part is which. One-time outside purchases would count too;
there are none. Code: `total_cost_of_ai.total_cost_of_ai`; plan:
`docs/total_cost_of_ai_plan.md`.

**Untagged**
A charge with no division tag and no matching allocation rule. Sunstone keeps it
and shows it as Untagged, never spreading it over divisions, so the gap stays
visible in allocation coverage.

**Use case**
One way a team uses AI on a group of task types, such as ticket reply drafting. The example
company has ten, two per team, defined once in `src/sunstone/company_simulation/use_cases.py`.

**Value captured**
The part of the value AI created that shows up in financial results. In the example company it
is cash saved: a team's overtime and contractor spend below its average month before AI, plus
planned hires not needed. Estimated, because it is compared with the months before AI, and
busy seasons and people leaving move it too. Realized. Code: `value_calculations.cash_saved`.

**Value created**
The operational gain AI produced, in dollars: staff time saved plus other savings (rework
avoided, payment errors caught), measured against the comparison group. Realized. Margin from
extra deals and renewals is shown beside it, not inside it. Code:
`metric_core.value_capture.value_created_by_use_case`.

**Value gap**
Value created minus value captured, for a team: value that AI produced but that has not
reached the budget yet, such as hours saved while overtime stayed flat. Estimated.

**Verdict**
For each use case: pays for itself, or costs more than it saves, when how sure is clear or
likely; otherwise too early to tell. Code: `value_calculations.verdict`.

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
