# Sunstone: preventive AI expenditure controls

A standalone, executable Python demonstration based on the conditional document
workflow in Nir Diamant's LangGraph tutorial in Tim Kiely's GitHub fork. It adds
financial admission checks **before each LLM request**, persistent reservations,+cumulative token accounting, budget-aware routing, and explicit safe stops.

**Delivery verified December 4, 2026.** No GitHub content was modified. No Sunstone
source code was accessed or assumed. No paid model request was made while building
or testing this package.

## Start here

Extract the ZIP and open a terminal in `sunstone-preventive-controls`.
Python 3.11 or newer is required; validation used Python 3.12.16.

```bash
python -m sunstone_controls demo --out-dir out/demo
python -m unittest discover -s tests -v
```

These commands require **no API key, third-party packages, or network connection**.
The default runner uses the standard library. It executes the same guarded node
functions as the real LangGraph adapter. Offline provider answers and token counts
are explicitly synthetic; they are not evaluations of either live model.

The demo creates nine scenario reports, a persistent SQLite control ledger, and an
event export. Use a new `--out-dir` on a later demo run; existing directories are
refused so earlier evidence is preserved. Pre-generated reports are in
`examples/sample_output/`.

To run the **actual LangGraph graph** offline, install its optional dependencies
once while connected, then run:

```bash
python -m pip install -e ".[graph]"
python -m sunstone_controls demo --engine langgraph --out-dir out/graph-demo
python -m unittest discover -s tests -v
```

With the live and graph dependencies installed, **84 tests pass with no skips**.
Without optional dependencies, the corresponding SDK/graph tests are skipped;
the financial-control, workflow, fake-adapter, and CLI tests still run offline.
See `docs/VALIDATION.md` for the recorded commands and results.

For PyCharm, open the extracted project, select a Python 3.11+ interpreter, and
create a Python run configuration using **module name** `sunstone_controls`,
parameters `demo --out-dir out/pycharm-demo`, and the project root as the working
directory. All internal project imports are absolute. A ready-to-run import
example is available with `python -m examples.import_example`.

## What was retained from the tutorial

The [inspected notebook](https://github.com/TheTimKiely/agents-towards-production/blob/fc83eed99643439ca5d9014d5f81490f3c312780/tutorials/LangGraph-agent/langgraph_tutorial.ipynb)
contains multiple graphs. This example follows its **final conditional graph**:

| Classification | Workflow | Model calls when fully completed |
| --- | --- | ---: |
| News / Research | Classify → extract entities → summarize → analyze sentiment | 4 |
| Blog / Other | Classify → summarize → analyze sentiment | 3 |

Each step analyzes the original document. The notebook's separate setup greeting
is not part of this count. The source graph uses `gpt-4o-mini` and does not include
monetary limits or expenditure reservations. This new implementation uses its own
prompts, strict category validation, JSON entity output, and an explicit control
path. `docs/SOURCES.md` records the inspected source identity and current API links.

## Implemented controls

| Control | Implementation and meaning |
| --- | --- |
| Per-call monetary limit | Reject a call whose reserved modeled cost exceeds its cap. |
| Per-run monetary limit | Check known usage estimates plus outstanding reservations plus the proposed call. |
| Shared scope limit | Aggregate all runs in the same budget scope and database; survives restarts. |
| Pre-call forecast | Record a planning estimate for input/output tokens and cost. |
| Conservative reservation | Use complete prompt UTF-8 bytes plus 256 framing tokens, uncached input rates, and the full output-token cap. This is an explicit heuristic. |
| Input/output/total token limits | Count observed tokens plus held token allowances before each admission. |
| Maximum calls | Enforce a separate call ceiling; a LangGraph recursion ceiling is also set. |
| Budget-aware routing | Select an explicitly approved cheaper model before dispatch if the preferred model is unaffordable. |
| Required work policy | News/Research extraction is required by default; an unaffordable required step stops with partial results. |
| Optional extraction | Only `extraction_policy: "optional"` permits a budget-based skip; result becomes `completed_degraded`. |
| Remaining-step headroom | Check affordability of mandatory summary and sentiment steps before spending on the current step. |
| Failure containment | Keep uncertain reservations, freeze the budget scope, and stop; no automatic generation retry. |
| Duplicate dispatch prevention | Existing run IDs and repeated run/step attempts are refused. |
| Evidence | Export stable event IDs, call IDs, decisions, rates, estimates, usage, identifiers, and hashes. |

All money uses integer billionths of a US dollar internally. JSON monetary amounts
are decimal strings. Configuration rejects negative, nonfinite, misspelled, or
otherwise invalid limits rather than guessing what was intended.

### The admission rule

For each model candidate, the atomic SQLite transaction checks:

```text
known usage-priced estimates
+ unresolved reservations
+ proposed call reservation
+ configured remaining-step headroom
<= applicable run/scope budget
```

The per-call limit is applied to the proposed call alone. Token and call ceilings
are checked alongside money. A rejected candidate makes no provider request and
consumes no reservation. A fallback is an alternative selected **before** dispatch;
it is not a retry after a possibly paid failure.

The transaction holds only the current call's reservation. Remaining-step headroom
is an affordability check, not an exclusive reservation of all future work. Other
runs may consume that capacity; every later request is checked again.

### What happens after dispatch

| Provider result | Accounting | Workflow action |
| --- | --- | --- |
| Completed, valid usage and business output | Replace reservation with usage-priced estimate | Continue |
| Valid usage but malformed classification or entity data | Account for usage first | Stop with invalid-output status |
| Incomplete/refused/terminal failure with valid usage | Account for consumed tokens first | Stop with partial results |
| Timeout/connection failure/missing usage | Retain the whole reservation as unresolved exposure | Freeze scope and stop |
| Queued/in-progress/unrecognized response | Treat usage as nonfinal; retain reservation | Freeze scope and stop |
| Usage exceeds reserved token or cost allowance | Record observed usage and its estimate, even if higher | Freeze scope and stop |
| Unsupported model/tier/cost category | Do not invent a price for it; retain reservation | Freeze scope and stop |

Unresolved reservations never expire automatically. The demo has no release or
reopen command. Resolving them in a real application requires billing/usage
evidence and an auditable reconciliation process. Deleting the ledger or inventing
a new scope is not reconciliation.

## Demonstrated results

These are exact results from the supplied **synthetic fixtures**, executed through
the real LangGraph adapter. Dollar values are modeled costs, not provider charges.

| Scenario | Calls | Terminal status | Known usage estimate USD | Unresolved reservation USD |
| --- | ---: | --- | ---: | ---: |
| Full News workflow | 4 | `completed` | 0.001852500 | 0.000000000 |
| Blog workflow | 3 | `completed` | 0.001160000 | 0.000000000 |
| Cheaper models selected | 4 | `completed` | 0.000555750 | 0.000000000 |
| Optional extraction skipped | 3 | `completed_degraded` | 0.000364500 | 0.000000000 |
| Required extraction blocked | 1 | `stopped_budget` | 0.000098250 | 0.000000000 |
| Zero run budget | 0 | `stopped_budget` | 0.000000000 | 0.000000000 |
| Cumulative token limit | 1 | `stopped_budget` | 0.000327500 | 0.000000000 |
| Extraction timeout | 2 attempted | `stopped_unknown_spend` | 0.000327500 | 0.003545000 |
| Usage above reservation | 2 | `stopped_estimate_overrun` | 0.003890000 | 0.000000000 |

The full News example consumes 465 synthetic input tokens and 46 synthetic output
tokens: 511 total. At the verified GPT-5.4 rates:

```text
(465 × $2.50 + 46 × $15.00) / 1,000,000 = $0.001852500
```

Using mini for those same fixture token counts gives $0.000555750. That arithmetic
does not establish equivalent quality, live token counts, or realized financial
savings. The fixture deliberately isolates control behavior.

The timeout example is more revealing: the completed classification has a
$0.000327500 usage estimate, while the uncertain extraction retains a $0.003545000
reservation. Exposure remains $0.003872500, and no summary or sentiment call is
sent. Billed charges remain `null`, including for that unknown attempt.

## Configure a single run

```bash
python -m sunstone_controls run --config configs/default.json --engine python --scenario news --db out/controls.sqlite --scope-id UC-DOC-ANALYSIS:2026-12 --output out/news.json --events out/news.events.jsonl
```

The JSON configuration is deliberately small and uses USD strings:

```json
{
  "per_call_limit_usd": "0.010",
  "run_limit_usd": "0.020",
  "scope_limit_usd": "0.100",
  "max_input_tokens": 100000,
  "max_output_tokens": 2048,
  "max_total_tokens": 102048,
  "max_calls": 4,
  "preferred_model": "gpt-5.4-2026-03-05",
  "fallback_model": "gpt-5.4-mini-2026-03-17",
  "extraction_policy": "required",
  "preserve_required_headroom": true
}
```

`max_output_tokens` in this configuration is the **cumulative run** allowance.
`output_caps` contains the separate per-request caps: classification 32, extraction
128, summarization 96, and sentiment 32 by default. They are sent to the provider
as `max_output_tokens`, including any reasoning or non-visible output tokens.

Use the same database and scope ID for a shared budget. A scope such as
`UC-DOC-ANALYSIS:2026-12` is an explicit period identifier, not an automatic reset
schedule. The code prefixes scopes with `synthetic:` or `live:`. Changing the limit
of an existing scope is rejected. A fresh run ID does not reset its shared scope.

Use `--text-file path/to/document.txt` for your own text. In offline mode, returned
answers remain fixtures; only the input-size calculation responds to that text.
The live model performs the actual classification. Exit codes: `0` completed or
explicitly degraded; `3` safely stopped; `2` configuration or local file failure.

## Optional live demonstration

The live adapter uses the current documented OpenAI Responses API. Its two
supported snapshots and verified standard global text prices are:

| Snapshot | Input USD / 1M | Cached input USD / 1M | Output USD / 1M |
| --- | ---: | ---: | ---: |
| `gpt-5.4-2026-03-05` | 2.50 | 0.25 | 15.00 |
| `gpt-5.4-mini-2026-03-17` | 0.75 | 0.075 | 4.50 |

Rates were verified **December 4, 2026** from the official
[GPT-5.4](https://developers.openai.com/api/docs/models/gpt-5.4),
[mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini), and
[pricing](https://developers.openai.com/api/docs/pricing) pages. A dated model
snapshot does not guarantee a fixed price.

Install the optional live dependencies, set `OPENAI_API_KEY` privately in your
environment or PyCharm run configuration, and run:

```bash
python -m pip install -e ".[live]"
python -m sunstone_controls run --live --engine langgraph --config configs/live.json --db out/live-controls.sqlite --scope-id UC-DOC-ANALYSIS:2026-12 --output out/live-result.json --events out/live-events.jsonl
```

This command makes paid API calls if admitted. `configs/live.json` chooses mini,
with a $0.005 per-call allowance, $0.020 run allowance, and $0.050 shared-scope
allowance. There is no preliminary paid greeting, token-counting request, or
automatic retry. User-selected limits are enforced against modeled exposure;
they are not a provider-certified invoice cap.

The rate card lives in `sunstone_controls/prices.json`, with version, sources,
verification date, and a SHA-256 digest recorded on each run. Live execution rejects
a future-dated card or one more than seven days old by default, before any
generation. Recheck official prices and model availability, then update the rates,
verification date and version. Do not merely change the date without verification.
Offline fixtures intentionally remain reproducible with the delivered price card.

The adapter fixes the normal global endpoint and standard service tier, disables
SDK retries, uses explicit output caps and a bounded timeout, requests no tools,
disables background/streaming/storage, and sets reasoning effort to `none`.
SDK construction and parsing were tested with a simulated transport. Account access,
current live availability, and answer quality have **not** been tested with a paid
request. See `docs/LIVE_API_VERIFICATION.md` for exact references and assumptions.

## Cost interpretation and Sunstone integration

Keep four distinct concepts:

| Field/concept | Meaning | Financial treatment |
| --- | --- | --- |
| Pre-call forecast | Expected token/cost estimate | Planning evidence |
| Reservation | Conservative allowance before dispatch | Outstanding control exposure until settlement |
| Usage-priced estimate | Returned token counts × versioned public rates | Estimated consumption cost |
| Billed charge | Evidence from provider billing export/invoice | Separate financial record; absent here |

Settlement **replaces** its reservation in exposure; it is not added to that
reservation. Cached tokens are part of input tokens and reasoning tokens are part
of output tokens. Neither is added twice. `billed_charge_usd` remains `null`, never
zero, because no billing evidence is imported.

The integration point is `run_document` and the exported JSONL control events.
Sunstone can ingest those events into whatever schema its actual code supports.
Use stable `event_id` keys for idempotent ingestion and `call_id` for the derived
per-call fact. Count settlements once; do not sum cumulative snapshots, forecasts,
reservations, and billed charges together.

The detailed Sunstone integration guide (included in the ZIP and supplied separately) provides an
absolute-import example, proposed field mapping, bill reconciliation guidance, and
the boundary between enforcement and retrospective reporting. It does not invent
Sunstone database tables or CLI commands. Importing traces after execution cannot
provide the preventive guarantee of a gate before dispatch.

## Practical limits

This is a working application control, with deliberate limits:

- The UTF-8-plus-framing input allowance is conservative for ordinary text but is
  not a certified token bound. A request can exceed its modeled allowance; observed
  overruns are recorded and stop further admissions. Charges already incurred
  cannot be undone.
- The price model covers global standard text inference for the allowlisted
  snapshots. Taxes, credits, negotiated prices, regional premiums, other service
  tiers, tools, audio, and images are excluded. Unexpected usage categories stop
  accounting safely rather than being silently priced as zero.
- SQLite coordinates processes using the same local database. Distributed hosts
  need a central transactional budget service or suitable database, plus assurance
  that every relevant request goes through it. Direct provider calls elsewhere
  remain outside its coverage.
- Safe stop preserves partial valid results. It does not claim a complete document
  analysis when required work is missing, nor does it certify equivalent quality
  after model fallback.
- The graph does not use checkpoint replay or node retries. The ledger blocks
  duplicate dispatch; it is not an exactly-once external execution protocol.
  Crash recovery and reconciliation need explicit production design.

## Package map

| Path | Purpose |
| --- | --- |
| `sunstone_controls/workflow.py` | Guarded business nodes, routing, stdlib runner and real LangGraph adapter |
| `sunstone_controls/ledger.py` | Durable atomic reservations, usage settlement, events and scope state |
| `sunstone_controls/pricing.py`, `prices.json` | Exact money arithmetic, forecasts, rate provenance and freshness |
| `sunstone_controls/config.py` | Budget and business-policy validation |
| `sunstone_controls/offline.py` | Deterministic provider fixtures and failure simulation |
| `sunstone_controls/live.py` | Optional verified OpenAI Responses adapter |
| `sunstone_controls/cli.py` | Runnable demos, single runs and event exports |
| `tests/` | Executable offline control, concurrency, adapter and graph tests |
| `examples/import_example.py` | Absolute-import integration example |
| `examples/sample_output/` | Actual synthetic demo reports and event evidence |
| `docs/` | Source provenance, live API, validation and Sunstone integration |

The upstream notebook is not redistributed. Its original author and fork are
credited in `docs/SOURCES.md`; the implementation and prompts here were newly
written for this demonstration.
