Connecting preventive expenditure controls to Sunstone
This package runs independently of Sunstone. No Sunstone source files, tables,
imports, migrations, or command names are assumed. Its SQLite database is a
separate control ledger. You can first run the demonstration, inspect its evidence,
then map those records to your actual Sunstone ingestion interface.
Place the control before expenditure
The control belongs inside the document-processing workflow, immediately before
each provider request. ControlledWorkflow._call estimates the request, obtains
an atomic reservation, records dispatch, invokes the provider, and settles the
reservation using returned token usage. Every generation in both execution engines
passes through that function.

Importing LangSmith traces into Sunstone supports retrospective attribution and
analysis. A trace importer cannot prevent a request that has already happened.
Sunstone can supply approved policies and consume control evidence; the workflow
must enforce those policies at dispatch time.

The source is the conditional section of Nir Diamant's tutorial in Tim Kiely's
fork,
inspected December 4, 2026. News/Research follows classification → entity extraction
→ summarization → sentiment, making four model calls. Blog/Other skips extraction,
making three. This original implementation adds financial admission and safe stop
paths. The default business policy requires extraction when the category calls for
it. Making extraction optional is an explicit configuration decision, and an
unaffordable optional step produces a degraded result.
Use the standalone Python API
Run this from the extracted project directory, or install the package with
python -m pip install -e .. All project imports below are absolute. The default
Python engine needs no third-party package or network connection.
import json
from pathlib import Path

from sunstone_controls.config import Settings
from sunstone_controls.domain import BudgetPolicy, usd_to_nanos
from sunstone_controls.ledger import Ledger
from sunstone_controls.offline import NEWS_DOCUMENT, OfflineProvider
from sunstone_controls.workflow import run_document

settings = Settings(
    budget=BudgetPolicy(
        per_call_limit_nanos=usd_to_nanos("0.010"),
        run_limit_nanos=usd_to_nanos("0.020"),
        scope_limit_nanos=usd_to_nanos("0.100"),
        max_input_tokens=100_000,
        max_output_tokens=2048,
        max_total_tokens=102_048,
        max_calls=4,
    ),
    extraction_policy="required",
)

with Ledger("sunstone-controls.sqlite3") as ledger:
    result = run_document(
        NEWS_DOCUMENT,
        OfflineProvider(category="News"),
        ledger,
        settings=settings,
        use_case_id="UC-DOC-ANALYSIS",
        scope_id="UC-DOC-ANALYSIS:2026-12",
        document_id="synthetic-document-001",
        mode="synthetic",
        engine="python",
    )
    events = ledger.events(result["run_id"])
    Path("sunstone-control-events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )
    print(result["status"])
    print(result["ledger"]["known_usage_estimate_usd"])
    print(result["ledger"]["held_reservation_usd"])
run_document creates a UUID run ID unless one is supplied. Reusing an existing
run ID is rejected; it does not resume or repeat a request. Repeated executions
with fresh IDs consume the same configured scope. The effective scope above is
synthetic:UC-DOC-ANALYSIS:2026-12; the mode prefix separates synthetic and live
ledgers within the same database. After installing the graph extra, changing
engine to "langgraph" exercises the LangGraph adapter with the same guarded
nodes. The live provider must be used with mode="live", a durable ledger, and a
fresh verified rate card; see LIVE_API_VERIFICATION.md and the README.

The result includes validated business outputs under data, terminal status,
reason, skipped_steps, selected models, and a ledger snapshot. The JSONL export
contains control evidence without raw document or response bodies. Keep document
IDs and any additional metadata free of confidential content as well.
Import evidence without counting it twice
One possible new staging table, to be designed for your actual Sunstone
database, is control_event_staging. This is a proposed contract, not an existing
Sunstone schema or an executable migration.
Proposed field	Source
event_id, unique primary key	event.event_id
schema_version, event timestamp/type	Corresponding top-level fields
run_id, scope_id	Corresponding top-level fields
use_case_id, document_id	event.metadata
call_id, nullable	event.payload.call_id, when present
mode, price version/digest	event.metadata
Full event JSON	Original exported record


Make ingestion idempotent on event_id. Re-importing the same export must create
no additional economic facts. Preserve the original event and track ingestion
batch/provenance separately. call_id links reservation, dispatch, settlement,
and uncertain-outcome events; it also supplies the unique key for a derived
per-call fact. A step denied before admission has no call ID and no execution
charge. UUID uniqueness does not substitute for an enforced database constraint.

Only call_settled contributes a completed call's usage-priced cost, using
payload.cost_nanos or payload.usage_priced_estimate_usd. Count that settlement
once per call. Read provider request and response IDs from
payload.details.provider_request_id and payload.details.response_id when
present. Never add a reservation to its subsequent settlement.

For outstanding exposure, derive the current state of each call: a reserved,
dispatched, or unknown call retains its allowance until resolved. Show those holds
separately from known usage estimates. An unknown outcome means unknown spend,
not a free request. Snapshot fields known_usage_estimate_usd,
held_reservation_usd, and exposure_usd provide this distinction directly.
Snapshots are cumulative views: adding successive snapshots duplicates prior
activity. Store the latest snapshot per run, or derive facts from events.

Input/output counters describe observed usage. Cached input tokens are already
inside input tokens; reasoning tokens are already inside output tokens. Do not
add either subset again. Unsettled calls instead consume
held_input_tokens and held_output_tokens for admission control.
Preserve the distinction between estimates and billing
The ledger's cost_kind distinguishes synthetic usage-priced estimates from
provider-usage-priced estimates. Both remain estimates. billed_charge_usd is
always null because this package imports no billing records. Preserve currency,
rate-card version, digest, verification date, and model identity with the cost.

Import actual billed charges into a separate financial record stream, deduplicated
using the billing source's own item identifiers. Match to a provider request ID
only where the billing source actually exposes a reliable matching identifier.
Otherwise reconcile at an honest aggregate level, such as provider, account,
model, scope, currency, and period; record allocation uncertainty. Do not fabricate
request-level precision from aggregate invoices. A financial view should select
billed or estimated cost for a given coverage area and disclose that basis, not
sum both for the same consumption.

Blocked requests, cheaper routing, and synthetic fixtures establish control
behavior. They do not prove realized savings, acceptable model quality, or
business benefit. Link independently measured outcomes by use-case/document/run
identifiers only after establishing their measurement method, baseline, and
attribution. Retain human-review and rework costs when evaluating cheaper routing.
Define the scope and operating limits explicitly
Treat scope ID, period, approved models, and limits as trusted application
configuration. Do not let document text or an LLM choose them. The example period
is a label with no automatic rollover. Creating a new scope starts a separate
allowance; changing a limit for an existing scope is rejected. A user-chosen new
scope would bypass a shared limit unless the surrounding application controls it.

All workers sharing a budget must use the same durable SQLite file and scope.
Atomic reservations protect cooperating connections. Separate databases do not
share a budget. For distributed services, use a suitable central transactional
store, such as PostgreSQL, or an enforced gateway reservation service. Ensure every
relevant provider request traverses the control; unmanaged API keys or alternate
dispatch paths remain outside its coverage.

Headroom protects the required remaining steps when evaluating admission, but it
is advisory: only the current call is reserved. Another run may consume that
capacity before the next step. Each later call is checked again and can stop
safely. A full-workflow completion guarantee would require reserving the whole
workflow atomically and reconciling those reservations separately.

Input-token allowance is a conservative heuristic, not a provider-certified upper
bound. Output caps, price freshness checks, and overrun detection improve control
but cannot guarantee an invoice ceiling. Observed usage above the reservation
freezes the run and scope after preserving the evidence. Timeouts or missing usage
retain holds. This demo provides no automatic expiry, release, or reopen operation
for uncertain calls. Production reconciliation needs an authorized, auditable
resolution process; deleting the database is not reconciliation.