Built and tested the standalone demonstration. It includes a **real LangGraph implementation, a dependency-free offline runner, 84 automated tests, nine recorded scenarios, and an optional live OpenAI adapter**.

**GitHub was not modified, and no paid API calls were made.**

## Download

- **Complete runnable package:** sunstone_preventive_controls_2026-12-04.zip[sunstone_preventive_controls_2026-12-04.zip](sandbox:/workspace/scratch/8d9c3a3b399f/deliverables/sunstone_preventive_controls_2026-12-04.zip)
- **Setup, controls, examples, and limitations:** Sunstone_Preventive_Controls_Guide.md[Sunstone_Preventive_Controls_Guide.md](sandbox:/workspace/scratch/8d9c3a3b399f/deliverables/Sunstone_Preventive_Controls_Guide.md)
- **Integration contract for your local project:** Sunstone_Integration_Guide.md[Sunstone_Integration_Guide.md](sandbox:/workspace/scratch/8d9c3a3b399f/deliverables/Sunstone_Integration_Guide.md)

The ZIP contains all source code, tests, configuration files, the versioned price card, sample outputs, and documentation.

## What the demonstration does

I verified the final conditional graph in [your notebook at the inspected commit](https://github.com/TheTimKiely/agents-towards-production/blob/fc83eed99643439ca5d9014d5f81490f3c312780/tutorials/LangGraph-agent/langgraph_tutorial.ipynb). The demonstration preserves its business workflow:

| Classification | Completed workflow | LLM calls |
|---|---|---:|
| News or Research | Classify → extract entities → summarize → analyze sentiment | 4 |
| Blog or Other | Classify → summarize → analyze sentiment | 3 |

Every model call now passes through the same financial control function. The LangGraph adapter uses the current documented `StateGraph` interface and conditional routing to reach an explicit termination node when a control stops execution. [Docs by LangChain](https://docs.langchain.com/oss/python/langgraph/graph-api?utm_source=chatgpt.com)

### Implemented controls

| Control | Behavior |
|---|---|
| **Configurable monetary limits** | Enforces limits per call, per run, and across runs sharing a budget scope. |
| **Pre-call estimates** | Records a forecast of input tokens, output tokens, and cost before dispatch. |
| **Spending reservations** | Reserves a conservative input allowance plus the full output-token cap before authorizing a request. |
| **Cumulative token accounting** | Tracks input, output, cached-input, and reasoning tokens, while enforcing input/output/total-token ceilings. |
| **Budget-aware model routing** | Tries an approved cheaper model when the preferred model cannot fit the budget, before any request is sent. |
| **Required versus optional extraction** | Required extraction stops the run if unaffordable. Explicitly optional extraction may be skipped, producing `completed_degraded`. |
| **Remaining-step headroom** | Checks that the current step leaves modeled capacity for required summarization and sentiment work. |
| **Safe termination** | Preserves validated partial results and gives a specific status and reason. |
| **Persistent shared-budget accounting** | Uses SQLite transactions so cooperating runs sharing the same database cannot independently reserve the same remaining money. |
| **Duplicate prevention** | Rejects reused run IDs and repeated dispatch of the same run/step. |

The default policy keeps entity extraction **required** for News and Research. A tight budget therefore cannot silently turn an incomplete analysis into a successful one.

The model fallback also has a deliberate boundary: **it happens before dispatch**. After a timeout or other uncertain outcome, the system does not try another model and risk paying twice.

## Run it offline

Extract the ZIP, open a terminal in `sunstone-preventive-controls`, and run:

```bash
python -m sunstone_controls demo --out-dir out/demo
python -m unittest discover -s tests -v
```

You need Python 3.11 or newer. These commands need **no API key, third-party packages, or network connection**.

The first command runs nine scenarios and writes their reports, event evidence, and a persistent control ledger. The default runner executes the same guarded business functions as the LangGraph version.

To exercise the **actual LangGraph graph**, install the optional dependencies once, then run the offline demonstration:

```bash
python -m pip install -e ".[graph]"
python -m sunstone_controls demo --engine langgraph --out-dir out/graph-demo
```

Use a fresh output directory for each demonstration run; the command preserves existing evidence by refusing to overwrite an existing demo directory.

For PyCharm, use a run configuration with:

- **Module name:** `sunstone_controls`
- **Parameters:** `demo --out-dir out/pycharm-demo`
- **Working directory:** the extracted project directory

All project imports are absolute. There is also an executable import example:

```bash
python -m examples.import_example
```

## Results from the supplied scenarios

These are **observed results from deterministic synthetic fixtures**, executed through the real LangGraph adapter. The token counts and responses are simulated; the unit prices come from the verified rate card.

| Scenario | Calls attempted | Result | Usage-priced estimate | Unresolved reservation |
|---|---:|---|---:|---:|
| Full News workflow | 4 | Completed | $0.001852500 | $0 |
| Blog workflow | 3 | Completed | $0.001160000 | $0 |
| Cheaper models selected | 4 | Completed | $0.000555750 | $0 |
| Optional extraction skipped | 3 | Completed with degradation | $0.000364500 | $0 |
| Required extraction unaffordable | 1 | Stopped at budget control | $0.000098250 | $0 |
| Zero run budget | 0 | Stopped before any model call | $0 | $0 |
| Cumulative token limit reached | 1 | Stopped before the next call | $0.000327500 | $0 |
| Extraction times out | 2 | Stopped; spend uncertain | $0.000327500 | $0.003545000 |
| Usage exceeds its reservation | 2 | Recorded overrun and stopped | $0.003890000 | $0 |

The cheaper-model example uses the same synthetic token counts to isolate the financial routing behavior. It **does not establish equivalent model quality or realized savings**.

The timeout case shows a particularly important behavior: the system retains the uncertain extraction’s reservation, freezes further spending in that scope, and sends no summary or sentiment request. It never assumes that a timed-out request was free.

## Estimates, reservations, and billed charges stay separate

The implementation distinguishes four concepts:

| Concept | What it represents |
|---|---|
| **Pre-call forecast** | The expected token use and cost before generation. |
| **Reservation** | The allowance used to decide whether the request may proceed. |
| **Usage-priced estimate** | Returned token counts multiplied by the versioned model rates. |
| **Billed charge** | An amount supported by independent provider billing evidence. |

For example, the synthetic classification call on the preferred model produces:

- **Pre-call forecast:** $0.000542500
- **Reservation:** $0.002002500
- **Usage-priced estimate after completion:** $0.000327500
- **Billed charge:** `null`

Settlement replaces the reservation with the usage-priced estimate. Those amounts are **not added together**.

For the complete four-call News example, the fixture reports 465 input tokens and 46 output tokens. At the verified GPT-5.4 rates:

\[
\frac{465 \times \$2.50 + 46 \times \$15.00}{1{,}000{,}000}
= \$0.001852500
\]

That remains an estimate, even though the arithmetic is exact for the fixture. The package imports no provider billing records, so `billed_charge_usd` remains `null` throughout.

Cached input is handled as a subset of input tokens, and reasoning tokens as a subset of output tokens. Neither is counted twice.

### The monetary limit has an honest boundary

**This is an application control over modeled expenditure exposure, not a guaranteed ceiling on the provider’s eventual invoice.**

The reservation uses the complete prompt’s UTF-8 byte count plus a 256-token framing allowance, uncached input pricing, and the full permitted output-token count. The framing allowance is an explicit planning assumption—not a provider-certified token bound.

If reported usage exceeds that allowance, the system records the higher usage estimate and stops further spending in the scope. It cannot undo a charge already incurred.

Remaining-step headroom is also an affordability check, not an exclusive reservation of the entire workflow. Another concurrent run could use that capacity before the next step; the next call must pass admission again.

## Optional live demonstration

The live adapter supports these fixed snapshots, using standard global text pricing verified **December 4, 2026**:

| Model snapshot | Input / 1M tokens | Cached input / 1M | Output / 1M |
|---|---:|---:|---:|
| `gpt-5.4-2026-03-05` | $2.50 | $0.25 | $15.00 |
| `gpt-5.4-mini-2026-03-17` | $0.75 | $0.075 | $4.50 |

These rates were checked against OpenAI’s official model and pricing pages. A fixed model snapshot does not freeze its price. [OpenAI API](https://developers.openai.com/api/docs/models/gpt-5.4?site_locale=en\&utm_source=chatgpt.com)

Install the live dependencies, set `OPENAI_API_KEY` privately in your environment or PyCharm configuration, then run:

```bash
python -m pip install -e ".[live]"
python -m sunstone_controls run --live --engine langgraph --config configs/live.json --db out/live-controls.sqlite --scope-id UC-DOC-ANALYSIS:2026-12 --output out/live-result.json --events out/live-events.jsonl
```

The supplied live configuration uses **GPT-5.4 mini** with:

- **$0.005 per-call limit**
- **$0.020 per-run limit**
- **$0.050 shared-scope limit**
- At most four calls
- Required entity extraction when applicable

Those limits apply to modeled exposure. The command makes paid requests only after admission.

The adapter uses the documented Responses API with an explicit output cap and standard service tier. It disables automatic retries, requests no tools, and uses synchronous calls with reasoning effort set to `none`. [OpenAI API Reference](https://developers.openai.com/api/reference/python/resources/responses/methods/create?utm_source=chatgpt.com)

There is no preliminary greeting or token-counting API request.

The rate card includes its sources, verification date, version, and digest. **Live execution rejects a card more than seven days old by default.** For a later run, recheck official pricing and model availability and update the card’s evidence—not just its date.

I verified request construction and response handling through the actual OpenAI SDK using a simulated HTTP transport. **Account access and live answer quality have not been tested through a paid request.**

## How this connects to Sunstone

The preventive control must run **inside the workflow, before the provider request**. Importing LangSmith traces afterward can support attribution and reporting, but cannot prevent expenditure that has already occurred.

This package gives you two concrete integration points:

1. **The standalone Python API.** Import `run_document`, `Ledger`, and the configuration classes using absolute imports. The included example demonstrates this without importing anything from your Sunstone project.
2. **The JSONL control-event export.** Feed those records into your actual Sunstone ingestion mechanism once you map its real schema.

The integration guide specifies the useful fields: use-case ID, document ID, run ID, budget scope, call ID, model, policy, price provenance, forecast, reservation, returned usage, routing decision, and stop reason.

For ingestion:

- Deduplicate events on their stable `event_id`.
- Use `call_id` to connect reservation, dispatch, settlement, and uncertain-outcome records.
- Count each settled call once.
- Keep outstanding holds separate from known usage estimates.
- Do not sum successive cumulative snapshots.
- Import billed charges through a separate financial record stream and reconcile them against estimates at the level supported by the billing evidence.

The guide proposes a staging contract without claiming that any particular table, migration, or CLI command already exists in Sunstone.

## Validation

With the optional dependencies installed, **all 84 tests passed with no skips**. The dependency-free run passes 68 tests and skips 16 tests that require the actual SDK or graph packages.

The tests cover monetary boundaries, cumulative tokens, concurrent reservations, restart persistence, duplicate prevention, required versus optional routing, malformed responses, stale prices, timeouts, unresolved usage, and estimation overruns. They also verify that ambient LangSmith tracing does not cause network activity during the offline graph run.

The resulting package gives Sunstone a concrete preventive-control experiment: an auditable decision **before expenditure**, followed by usage reconciliation and clearly labeled financial evidence.