# Claude Code prompt: measure contract extraction (accuracy, tokens, cost, refusals)

Paste everything below the line into Claude Code, from the Sunstone repository root.

---

## Goal

Add a measured evaluation of `sunstone contract extract`. Run a fixed set of reviewed test cases through two models, score each answer field by field against its reviewed answer, and record the results in PostgreSQL with full provenance. The models are an inexpensive Claude model and a Qwen model served on my local network.

This evaluation is my proof of hands-on AI engineering, so the measured results matter more than anything else here. Every figure must be traceable from the report back to the run, the model calls, the packet files and the reviewed answer. At a minimum, each run reports:

- accuracy
- tokens
- cost
- refusals

Read `docs/CONTRACT_EXTRACTION.md`, `docs/FINDINGS.md`, `docs/ARCHITECTURE.md`, `docs/PROVIDER_BILLING.md` (provenance and logging sections) and `CLAUDE.md` before planning.

## How we work

- **Plan first, then wait.** Write the plan described in "Phase 0" and stop until I answer its questions. Don't write code before I approve the plan.
- **Ask whenever you're unsure.** If a choice is unclear, or my input would give a better result, ask. Don't guess.
- **Names follow the domain.** Use domain-driven names that say what a thing is (`ContractEvaluationRun`, `FieldScore`, `reviewed_answer`), not clever made-up ones. Prefer clarity over slickness, keep the code readable, don't repeat yourself, and keep abstractions sensible.
- **Log what happens.** Log every step in plain sentences, with the source, destination and size of the data, to the console (INFO) and `logs/sunstone.log` (DEBUG), the same way the billing commands do.
- **Never hide a stack trace.** Don't swallow exceptions, and never put a secret or API key in a log.
- **Don't commit, push or deploy** without my approval.
- **Environment:** Windows, PowerShell, PyCharm, uv.

## Never write reviewed answers

`expected_extraction.json` files are human-reviewed answer keys. Never create or edit one, never fill one from model output, and never "fix" one so that a model's answer passes. You may create the folder template and the `case.toml` for a case I name. I will write every reviewed answer myself.

Changed on 2026-12-21: in the reviewed answer editor, a model I choose may draft an answer with the production extraction. The draft stays unreviewed until I have corrected it and marked it as reviewed, and the model's name is kept in `answer_draft.json`. The rest of this section still holds.

## Phase 0: investigate and plan (then stop)

Find out, and report:

1. **`fact_evaluation`:** whether any `sql/` migration creates it, and if so, its columns and whether anything writes to it.
2. **`structured_answers.py` and `contract_extraction.py`:**
   - how the Claude call, the rule checks, the quote check and the three attempts work
   - what the extraction record holds (files, SHA-256, model, attempts, tokens)
   - whether input, output, cache-write and cache-read tokens are kept separately
3. **The provenance pieces:** the event types in `provenance.py` and in the `provenance_events` CHECK constraint, and what adding new ones would take.
4. **The existing sample:** whether its order form and `expected_extraction.json` can become test case `CASE-001` without changing either file.

Then propose the plan for Phases 1 to 5 below, with the files you'd add or change and the migration you'd write. List your questions. Mine for the Qwen server are under "Phase 2".

## Phase 1: test cases and the scorer (no model calls)

**Test case layout**, committed to Git:

```
evals/contract_extraction/
    CASE-001-seat-pricing/
        order_form.md              packet files, never edited
        expected_extraction.json   reviewed answer (written by me)
        case.toml                  id, title, what it tests, source, reviewed_by, reviewed_on
```

- Validate every case on load. Every `expected_extraction.json` must parse as `ContractExtraction` and pass its rules. Each case gets the SHA-256 of every file in it.
- A case whose reviewed answer is missing or invalid is reported and skipped, never scored.

**Scorer** (pure functions, no I/O), comparing a model's extraction with the reviewed answer:

- **Field results:** each field is `correct`, `wrong`, `missing` or `extra`.
- **Matching price terms:** pair each reviewed price term with the model's by normalized service name, then price type (contracted or list). An unmatched reviewed term is `missing`; an unmatched model term is `extra`. Show me the normalization rule in the plan.
- **Comparison rules:**
  - Amounts and quantities compare exactly as `Decimal`.
  - Currencies and dates compare exactly.
  - Service names and pricing units compare after normalizing letter case and spacing.
  - Quotes aren't compared word for word, because the quote check already proves they're on their page.
- **Terms not found:** scored as a set, so a term the contract doesn't state must be reported as not found.
- **Per-case figures:** the share of fields correct, whether the case is fully correct, and the counts of wrong, missing and extra fields.

**Tests:** pytest with small cases I can check by hand. Cover each field result, price-term matching, terms not found, and a case that is fully correct. Use a fake model client, never an API.

## Phase 2: two model clients and the evaluate command

**One interface, two implementations,** so the evaluation loop doesn't know which model it calls:

- **Claude**, through the existing structured-outputs path, unchanged in behaviour. Model from config; I want an inexpensive Claude model.
- **Qwen on my local network**, through its server's API. Confirm in the plan how that server constrains output to a JSON Schema. If it can't, the reply still goes through the same rule checks, quote check and three attempts, and the run records that the schema wasn't enforced by the server.

**Both clients go through the same rule checks, quote check and attempt limit**, so the comparison is fair. The prompt and the schema sent must be identical, apart from what each API requires; record a hash of each.

**Questions to ask me about the Qwen server:**

1. Its address and port.
2. The serving software (for example Ollama, vLLM or LM Studio).
3. The exact model name and quantization.
4. Its context length. If the server truncates long prompts silently, a cut-off packet would score as a model error. Detect truncation by comparing the prompt tokens the server reports with our estimate, or refuse packets that don't fit, and log it either way.
5. Whether the server has a usage or token count in its replies.

**Config:** add a `[contract_evaluation]` section to `config.example.toml`:

- the two models
- Qwen's base URL
- repetitions per case
- the price table

Secrets stay in `.env`.

**Command:**

```powershell
sunstone contract evaluate evals\contract_extraction --model claude --repetitions 3
sunstone contract evaluate evals\contract_extraction --model qwen --repetitions 3
sunstone contract evaluate evals\contract_extraction --model claude --dry-run   # cases, call count, cost estimate; no calls
sunstone contract evaluate evals\contract_extraction --model claude --case CASE-003
```

- `--dry-run` validates every case and prints the number of calls and the estimated cost, then stops.
- A budget cap in config refuses a run whose estimate exceeds it.
- The run stops after 3 consecutive call failures (API errors, not refusals). It still saves what it has and marks the run `partial`.

**What each run measures and records,** per case and repetition, and per attempt where it applies:

| Measure | Notes |
| --- | --- |
| Accuracy | share of fields correct; fully correct yes or no; wrong, missing and extra counts; terms-not-found result |
| Refusals | refused after the last attempt yes or no, and the rule or quote problems that caused it |
| Attempts | number used, and each attempt's problems |
| Tokens | input, output, cache write and cache read, separately, as the API reported them; `null`, not 0, when not reported |
| Cost | Claude: tokens × the price table, which holds price per token type, its source URL and the date I checked it. Evidence class `CALCULATED`, never presented as billed. Qwen: API cost 0; any estimate of hardware or power cost is an optional configured rate, labelled `MODELED` |
| Time | seconds per attempt and per case |
| Identity | model name and version as returned by the API, prompt hash, schema hash, ontology version, Git commit, packet SHA-256s, reviewed-answer SHA-256 |

**Run summary:** the run also reports these totals:

- overall field accuracy
- the share of cases fully correct
- accuracy by field type (prices, dates, billing terms, terms not found)
- the refusal rate and mean attempts
- total and mean tokens per case
- total cost
- mean time per case
- **cost per fully correct extraction**, where refused and failed runs stay in the cost, matching Sunstone's cost-per-successful-outcome rule
- variation across repetitions: for each case, how many repetitions were fully correct

**Raw evidence on disk:** each run gets its own folder, `data/local/evals/contract_extraction/<run id>/`:

- `responses.jsonl`: every raw model reply, unchanged
- `results.jsonl`: scored results
- `run.json`: summary and identity

Record each file's SHA-256 in the run record.

## Phase 3: PostgreSQL and provenance

**Migration:** propose tables after Phase 0's finding on `fact_evaluation`. My starting idea:

- **`eval_run`:** one row per run, with identity, settings, status and summary figures.
- **`fact_evaluation`:** one row per case per repetition, with the measures above. Field-level results go in a `jsonb` column.

Follow the existing conventions: `use_case_id` and `workload_id`, plus an evidence class on the cost. Register a real use case for Sunstone's own contract extraction (propose the ID) and one workload per model. Loading follows the existing `ingestion_batch` pattern, in one transaction.

**Provenance:** chain every step in `data/provenance/events.jsonl`, sharing the run's `run_id`:

- `api_request` for each model call
- `transformation` from packet to extraction
- an evaluation event from extraction plus reviewed answer to score
- `file_load` into PostgreSQL

The chain must run from the packet's SHA-256 to the row in `fact_evaluation`. If a new event type is needed, include the CHECK-constraint migration and the update to the `CLAUDE.md` table.

**Tests:** a PostgreSQL test on a disposable database, skipped without one, like the others. It loads a fake run and checks:

- the rows written
- the totals against `run.json`
- the provenance links

## Phase 4: the report and the docs

**Report command:**

```powershell
sunstone contract eval-report                          # latest run per model, side by side
sunstone contract eval-report --run <run id> --markdown
```

- It prints the comparison table from PostgreSQL: one column per model, one row per measure from the run summary.
- It includes the number of cases and repetitions, and the data-as-of time.
- `--markdown` prints the same table ready for the README.
- Every figure comes from the database, never from memory or a file the report wrote itself.

**Docs:**

- **`docs/CONTRACT_EXTRACTION.md`:** a new section, "Measuring accuracy". It covers how to add a test case, the scoring rules, the measures and what they don't prove, and how to trace one figure back to its packet.
- **README command reference.**
- **Glossary entries:** reviewed answer, field accuracy, fully correct, refusal rate, cost per fully correct extraction.

**PyCharm:** document two Run configurations, with **module** `sunstone`:

- `contract evaluate evals\contract_extraction --model claude --repetitions 3`
- `contract eval-report`

Also add one pytest configuration for the scorer tests.

**A walkthrough in the docs that traces one figure:**

1. the report's accuracy figure
2. `eval_run`
3. the `fact_evaluation` rows
4. the provenance events
5. the raw reply in `responses.jsonl`
6. the packet file and its SHA-256

Give the SQL for each step, as `DATA_FLOW_WALKTHROUGH.md` does.

## Phase 5: dashboard (a separate step, after I've run real evaluations)

Propose, but don't build until I ask, an **AI quality** section on the dashboard, labelled as real data next to the synthetic company. It would show:

- accuracy and cost per fully correct extraction by model
- the fields most often wrong
- results run over run

It reads only PostgreSQL, through calculations defined once in `metric_core`.

## What this must not claim

- **No overreach from a small sample.** With fewer than about 20 cases, the report says so beside the figures; no statement says one model is "better" from a handful of cases.
- **Cost labels.** Calculated cost is labelled calculated, and modelled cost is labelled modelled. Neither is presented as billed cost.
- **What a pass means.** A passing quote check shows the words exist, not that they were read correctly. The docs keep that caution.
