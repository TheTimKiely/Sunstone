# Contract extraction: commercial facts from vendor contracts, constrained by an ontology

`sunstone contract extract` reads a vendor contract packet (an order form, a price list) and
asks the Claude API for three things: the contract period, how the vendor bills, and the price
of each service. The answer must obey the **contract ontology**, the classes, allowed values
and rules in `src/sunstone/contract_ontology.py`. An answer that still breaks a rule after
three tries is refused, never returned.

The ontology is kept small on purpose. "Parts to add when they are needed" below lists what
the renewal review in `info_extraction/` would add later.

## What it does

```text
contract packet: order_form.pdf, price_list.pdf, ...
        │   each page's text, numbered (contract_extraction.py)
        ▼
Claude API, with ContractExtraction's JSON Schema    structured outputs: the reply has this shape
        │
        ▼
the ontology's rules (contract_ontology.py)   and   every quote is on the page it names
        │                                                   │
        └──────── any problem goes back to the model ◄──────┘   (up to 3 attempts)
        ▼
the extraction record, as JSON: the facts, and the files, model and tokens behind them
```

## Run it

1. `pip install -e ".[ai,pdf]"` (`pdf` is needed only for PDF contracts).
2. Put your Anthropic API key in `.env` at the project root, which is not committed, under
   the name `ANTHROPIC_API_KEY`: `ANTHROPIC_API_KEY=sk-ant-...`
3. Run the fictional sample order form:

```powershell
sunstone contract extract evals\contract_extraction\CASE-001-seat-pricing\order_form.md `
    --output data\contracts\example_ai_vendor.json
```

For a real contract, keep the files under `data\raw\contracts\<vendor>\` and the extraction
under `data\contracts\`. Both are inside `data\`, which is not committed: contracts hold
prices and names that should not go into Git. The contracts in `evals\contract_extraction\` are
the exception: they are fictional, samples, or already published, and each `case.toml` says where
its contract is from. They still name real companies and people, so remove them before making
this repository public. Treat the files in `data\raw\` as you would
downloaded billing files: never edit them.

In PyCharm, a Run configuration with **module** `sunstone` and the parameters
`contract extract <files> --output <file>` runs the same command, and can be debugged.

The log shows each step: the files read (with their size and checksum), each attempt (with
the tokens used), any problems sent back to the model, and the result.

## The ontology

| Class | What it holds | FOCUS terms |
| --- | --- | --- |
| `ContractExtraction` | The root: the vendor, the contract period, the billing terms, the price terms, and the terms not found | `ServiceProviderName` |
| `ContractPeriod` | The contract's first and last day | `ContractPeriodStart`, `ContractPeriodEnd` (calculated) |
| `BillingTerm` | Which charges, how often they are invoiced (the billing period), and the days until payment is due | `ContractCommitmentPaymentInterval` values |
| `PriceTerm` | One price: the service, contracted or list, per unit or for a whole quantity, the amount, currency, pricing unit and quantity | `ContractedUnitPrice`, `ListUnitPrice`, `PricingUnit`, `BillingCurrency` |
| `EvidenceQuote` | The document, page and exact words behind each fact | |
| `TermNotFound` | A key term the documents do not state | |

That is 25 fields. FOCUS names and allowed values are those of FOCUS 1.4, the newest version in
Sunstone's FOCUS catalog (`src/sunstone/schemas/focus_catalog.json`); a test checks that the
billing frequencies are FOCUS's.

## How the output is constrained: three layers

**1. The schema.** `ContractExtraction`'s JSON Schema goes to the Claude API with the request,
and structured outputs make the reply that shape: the same fields, types and allowed values.
The field descriptions and class docstrings are in the schema, so they are part of the prompt.

The API compiles the schema into a grammar, and limits how large that grammar can be. The
limit has no published number, so only a real request shows whether a schema fits. What makes
a grammar large: fields that can be null, dates, lists inside lists, and the number of fields.
Add fields with that in mind.

To see the schema that is sent:

```python
import json
import anthropic
from sunstone.contract_ontology import ContractExtraction

print(json.dumps(anthropic.transform_schema(ContractExtraction), indent=2))
```

**2. The rules.** What a schema cannot say is checked when the reply arrives, by each class's
`broken_rules()`:

- Every number taken from the contract (an amount, a quantity, the days until payment) must be
  written in that fact's own quotes. A model that divides $12,000 by 100 users and reports
  $120 is sent back; Sunstone does that division (`PriceTerm.unit_price`) and says so
  (`unit_price_is_calculated`).
- A total price needs its quantity; a currency is an ISO 4217 code such as USD.
- The contract period, billing terms and prices are each either extracted or reported in
  `terms_not_found`.

**3. The quotes.** `contract_extraction.py` checks that every quote is on the page of the
document it names, ignoring differences in spacing, quotation marks, dashes and table
separators.

### What the checks do not prove

A quote being in the contract shows the words exist, not that they were read correctly. The
extraction is for a person to review, with each fact's words beside it. The way to measure how
often it is right is to compare it with reviewed answers: see "Measuring accuracy".

## Reading the output

Each price term carries the values as written and what Sunstone calculated from them:

```json
{
  "evidence": [{"document_file": "order_form.md", "page": 1,
                "quote": "| AI Assistant Seats - Standard | 8 users | $40.00 per user per month | Monthly in advance |"}],
  "service_name": "AI Assistant Seats - Standard",
  "price_type": "contracted",
  "price_basis": "unit_price",
  "amount": "40.00",
  "billing_currency": "USD",
  "pricing_unit": "user per month",
  "quantity": "8",
  "unit_price": "40.00",
  "unit_price_is_calculated": false
}
```

- `price_type` says which price it is: `contracted` (what this customer pays, FOCUS
  `ContractedUnitPrice`) or `list` (the public price, FOCUS `ListUnitPrice`).
- Money is written as text (`"40.00"`), so no amount passes through floating point.
- The contract period also has `contract_period_start` and `contract_period_end`, as FOCUS
  writes them: periods include their start and exclude their end, so a contract whose last day
  is April 30 ends at the start of May 1.

The record around the extraction says where it came from: each file's size and SHA-256
checksum (so a changed file can be told from the original), the ontology and FOCUS versions,
the model, the number of attempts, and the tokens charged.

## The sample

`evals/contract_extraction/CASE-001-seat-pricing/order_form.md` is a fictional order form from
Example AI Vendor, the AI vendor of Sunstone's example company: seats at $40 and $60 a month,
Model API token prices, a list price beside the contracted one, and onboarding with no price
("under a separate Statement of Work"), which must be reported as not found rather than given
a price. `expected_extraction.json` is its reviewed answer; the tests use it as the model's
reply, so they run without an API key.

The order form also has commitments and renewal terms, which this ontology does not extract
yet. `docs/examples/contract_packet_example_ai_vendor/amendment_1.md` changes one price and the notice period; it is kept for when amendments
are added.

## Read and edit the reviewed answers

The reviewed answer editor shows any case in `evals/contract_extraction/` as a page: the facts
as fields, beside the contract with the chosen fact's quotes highlighted. It runs only on this
computer, and no model fills anything in.

```powershell
scripts\run_reviewed_answer_editor.bat
```

Then open http://127.0.0.1:8508.

- **A case with no answer yet** shows its contract and a **Start the answer** button. The button
  saves an empty answer for you to fill in.
- **An edit is saved to `expected_extraction.json`** when you leave the field or press Enter.
  Only the edited lines of the file change.
- **An edit that breaks a rule is not saved.** A window gives the rule and how the edit breaks
  it, and the field goes back to its saved value. The rules are the ontology's, the check that
  each quote is in the contract, and that names are not empty.
- **Change fields together** saves several changes to a fact as one edit, for changes that are
  only right together, such as an amount and its quote.
- **Mark as reviewed** writes your name and the date in `case.toml`. Any later change to the
  answer clears them, because the review was of the earlier answer.
- **Accepted wordings** are your own decisions that another wording means a name or unit in
  the answer. They are saved in `case.toml`, and they win over the judge model's decisions
  (see [Measuring accuracy](#measuring-accuracy)).
- **A file changed by another program** since the page read it is never overwritten. The page
  reads it again and asks you to repeat the edit.

## Measuring accuracy

`sunstone contract evaluate` extracts every reviewed case with a model, several times each, and
compares each answer with the reviewed one, field by field.

```powershell
sunstone contract evaluate evals\contract_extraction --model claude --dry-run
sunstone contract evaluate evals\contract_extraction --model claude
sunstone contract evaluate evals\contract_extraction --model qwen --case CASE-001 --repetitions 1
```

`--dry-run` checks the cases and shows the number of calls and the estimated cost, and calls no
model. The models, repetitions, cost limit and prices are in `config.toml` under
`[contract_evaluation]`; `config.example.toml` explains each one.

**Both models get the same treatment**: the same instructions, schema, packet, rules, quote
check and three attempts. One thing differs. The Claude API shows the model the schema, with
its field descriptions, but Ollama only uses it to restrict the answer, so Qwen's prompt also
has the schema written in it.

**Names and units are scored by meaning.** A model can name the right thing in other words:
"Seats, standard plan" where the reviewed answer says "Standard plan seats". Amounts, dates,
currencies and the allowed values are compared exactly. So is a name or unit worded as in the
reviewed answer: it is right with no further check. Any other wording goes to a judge model,
which reads the contract and says which reviewed name or unit, if any, the wording means.

- **The judge is a model on your own Ollama server** (`judge_model` in `config.toml`), so the
  contract stays on your network and judging has no API cost. `--no-judge` leaves it out.
- **It is asked twice**, with the reviewed wordings listed in opposite orders, because a model
  favours an answer by its place in a list. Two answers that differ count as "different", and
  the results list the wording for you to decide.
- **It is not told which model wrote the wording**, or what amounts and dates the model gave
  with it. It reads those only in the contract.
- **Each decision is saved once**, with the judge's reasons and its exact build, in
  `judge_decisions.json` in the case's folder, and reused on later runs. So the same answer is
  scored the same way every time, and downloading the judge model again changes nothing. The
  judge is asked again only when the question changes: another judge model, new instructions
  for it, a changed contract, or other names in the reviewed answer.
- **Your decisions win.** In `case.toml`, `accepted_wordings` says a wording means a name or
  unit in the reviewed answer, and `rejected_wordings` says it means none of them;
  `evals/contract_extraction/TEMPLATE/case.toml` shows both. The judge never writes `case.toml`
  or the reviewed answer, and you never have to list wordings for the judge to work.
- **A less exact unit is not the same unit.** "1,000 messages" is not "1,000 outbound
  messages". A unit worded exactly like another unit in the reviewed answer means that one.

**How far to trust the judge.** A judge is a model, and can be wrong. Three checks show how far:

- **The reviewed answer's own names and units.** They are known to differ from one another, so
  before a run the judge is asked about each one as if a model had written it. A judge that
  takes one for another is too lenient for that case, and the results say which.
- **Your decisions.** For every wording you have accepted or rejected, the results show how
  often the judge decided as you did, for each model that wrote those wordings. A judge that is
  also the model being measured can favour its own wording, and this is where that would show.
  Until you have decided some wordings, how often the judge is right on your contracts is not
  measured.
- **Wordings whose meaning is known.** `tests/test_wording_judge_live.py` asks the judge about
  22 wordings from the sample case, and passes when it matches none to the wrong name. Run it
  after changing the judge model or its instructions:

  ```powershell
  $env:SUNSTONE_TEST_JUDGE_URL = "http://localhost:11434"; pytest tests\test_wording_judge_live.py
  ```

**What the results mean:**

| Result | Meaning |
| --- | --- |
| Fields correct, by meaning | Correct fields divided by all fields: correct, wrong, missing and extra. A name or unit is correct when it means the reviewed one. Every other figure in the table is by meaning too |
| Fields correct, by exact wording | The same, when a name or unit counts only if worded as in the reviewed answer. A list item whose name is worded differently may then pair with no reviewed item, so all its fields count as missing and as extra |
| Names and units the judge decided | Names and units worded differently from the reviewed item they were paired with, which the judge settled: how many it called the same, how many different. A name it matched to nothing often leaves its whole item unpaired; those fields count as extra, not here |
| Names and units you decided | Fields settled by your accepted and rejected wordings in `case.toml` |
| Fully correct | Extractions with every field correct |
| Refused | The answer still broke a rule after three attempts. Every field counts as missing |
| Cut off or declined | The answer reached the token limit, or the model would not answer. Also scored as missing |
| Calls failed, packets too long | The model was never measured, so these are not scored |
| Judge | The judge model and its exact build, and how many wordings it decided for the first time in this run. The rest came from `judge_decisions.json` |
| API cost | Tokens times the price table: a calculated cost, not a billed one. Refused extractions count. A model on your network has none, and its hardware and power are not counted |

**The cost limit.** A run whose estimate is over `maximum_cost_usd` makes no calls. During a
run, an extraction that could pass the limit is not started. Three failed calls in a row also
stop a run. So does a judge that fails during a run: the answer it could not decide keeps its
tokens and cost, and is not scored. A stopped run keeps its results and is marked `partial`.

**Following accuracy over time.** Each run is stored in PostgreSQL when it ends. To see what is
stored:

```powershell
sunstone contract eval-report
sunstone contract eval-report --run 20261221T045144Z-95c0d0e2 --markdown
```

The first shows the latest run of each model side by side, then one line per run. Every figure
comes from the database. The second shows one run, as Markdown to paste into a document.

- **Every run is scored under the same rulings.** After you accept or reject a wording, or
  correct a reviewed answer, score the stored answers again. The model measured is not called;
  the judge is asked only about wordings it has not decided yet:

  ```powershell
  sunstone contract eval-load evals\contract_extraction
  ```

  Each new run does this too. The score a run first got stays beside the new one, as "When first
  scored".
- **Every line counts the same contracts**, so adding a contract does not move the line. The
  first run in the list sets the contracts. A later run that did not answer all of them, or that
  stopped early, is left out, and the report says why.
- **When a contract file changes**, answers to the earlier file keep their last score and leave
  the list.
- **`--outside-trend "reason"`** on `eval-load`, with a run's folder, leaves that run out for a
  reason of yours. It works for runs stored before, too.

**Where runs are stored.** In the database of the install that runs the command: each run in
`sunstone.eval_run`, and each contract and repetition in `sunstone.fact_evaluation`. Before any
model is called, the command checks that the database can take the run. `--no-load` keeps the
results in files only. A `--no-judge` run is not stored, because its scores would not compare
with the others. To store a run that is only in files, give its folder:

```powershell
sunstone contract eval-load evals\contract_extraction data\local\evals\contract_extraction\20261221T045144Z-95c0d0e2
```

Storing a run twice changes nothing. A run is refused when its results file has changed, or when
its rows do not add up to the totals in its `run.json`. Evaluation runs do not enter any spend or
value figure.

**Tracing one figure back to its contract.** This query starts at one extraction's score and
follows each step to the ones it was made from: the score, the extraction, then each call to the
model and the judge. Every step carries the SHA-256 of the contract files, which
`Get-FileHash <case folder>\order_form.md` gives for the file itself.

```sql
WITH RECURSIVE steps AS (
    SELECT p.* FROM sunstone.provenance_events AS p
    JOIN sunstone.fact_evaluation AS e ON e.score_event_id_when_run = p.event_id
    WHERE e.eval_run_id = '<run id>' AND e.case_id = 'CASE-001' AND e.repetition = 1
    UNION
    SELECT p.* FROM sunstone.provenance_events AS p
    JOIN steps ON p.event_id::text = ANY(steps.inputs)
)
SELECT event_time_utc, event_type, source, status,
       request_parameters ->> 'ContractSha256' AS contract_sha256
FROM steps ORDER BY event_time_utc;
```

`score_event_id` starts at the current score instead, whose event also names the rulings and
judge decisions it used, by SHA-256. Runs made before December 21, 2026 recorded no steps of
their own, so their trail starts at the load.

**What is saved in files**, in `data/local/evals/contract_extraction/<run id>/`, which is not
committed:

- `responses.jsonl`: every reply from the model, whole
- `results.jsonl`: each extraction's field results, who decided each name and unit (the
  wording, you or the judge), attempts, tokens, cost and time
- `run.json`: the summary, the exact model and settings, the judge and its instructions, the
  prices, the Git commit, the exact instructions and schema sent, and the SHA-256 of the case
  files, of each case's judge decisions and of the two files above

The judge's decisions are saved with the case, in
`evals/contract_extraction/<case>/judge_decisions.json`, so that anyone who scores the same
answers gets the same result. Run one evaluation at a time: two at once write the same file, and
the one that saves last drops the other's new decisions, which are then asked again on a later
run.

**What the figures do not prove:**

- With fewer than 20 cases, they do not show that one model is better than another.
- Repetitions close together read Claude's prompt cache, so Claude's input can cost less than it
  would for one contract on its own.
- **Fields correct by meaning rests on the judge.** It is as right as the judge's decisions
  are, and the three checks above bound that only as far as they go. Fields correct by exact
  wording rests on no model, and is always shown beside it.
- **A case is one contract.** A model that does well on CASE-001 may do worse on a longer or
  less tidy packet.
- **The judge reads the whole packet with every question.** A packet too long for
  `judge_context_tokens` stops the run with an error. The packet is never cut short to fit.

**No reviewed answer is written into a prompt.** A model reads the instructions and the field
descriptions before it reads the contract, and could copy an answer written there. A test checks
that no name, unit, date, price or payment term from any case's reviewed answer appears in what
a model reads, including the judge's instructions
(`tests/test_contract_prompts_hold_no_reviewed_answers.py`). It covers every case in the folder.

## Limits

- **Scanned PDFs** (pictures of pages) have no text. They need OCR first.
- **A number written only in words** ("sixty days", with no "(60)") cannot pass the check that
  numbers are written in the quotes, and the extraction is refused.
- **Prices have no dates of their own.** A price that changes partway through the contract,
  as in an amendment, appears as two price terms, with the dates only in the quotes.
- **Cost.** The packet is sent in full, about one token for every four characters of text. It
  is marked for the prompt cache, so a correction attempt reads it back at about a tenth of
  the price. The tokens are in the log and in the record.

## Parts to add when they are needed

Each is a class or a few fields in `contract_ontology.py`, with its rules, a key term in
`KeyTerm`, and an entry in the sample's reviewed answer.

| Part | What it adds | Why you might need it |
| --- | --- | --- |
| Price periods | The dates each price applies, and FOCUS `ChargeFrequency` (one-time, recurring, usage-based) | Prices that change partway through a contract |
| Commitments | Minimum spend or minimum quantity over a period (the FOCUS contract commitment columns) | What cannot be cut before renewal |
| Renewal and notice | Automatic or not, notice period and unit, limits on cuts and on price rises | When notice is due, and what can change at renewal |
| Amendments and conflicts | IDs on each fact, and which fact a later document replaced | Packets with amendments |
| Documents and contract ID | Each document's kind and date, and FOCUS `ContractId` | Linking a contract to billing data |

## Next steps

### Review more contracts

One contract is not enough to compare models. About 20 reviewed cases are needed before the
figures say much.

### Move to an RDF ontology

The Claude API constrains its output with a JSON Schema, so the call keeps using one, from
Pydantic or another source. What RDF adds is a vocabulary shared with other standards, links
between facts across contracts, SPARQL queries, and graph-wide rules. Each part of the
Pydantic ontology has an RDF counterpart:

| Pydantic | RDF |
| --- | --- |
| A class (`PriceTerm`) | An OWL class (`sun:PriceTerm`) |
| A field (`amount`) | An OWL datatype property, with its range (`xsd:decimal`) |
| An enum (`PriceBasis`) | A class whose members are named individuals |
| A reference (`document_file`) | An object property between two nodes |
| `EvidenceQuote` | `prov:wasDerivedFrom` from the fact to the quote (PROV-O) |
| A rule in `broken_rules()` | A SHACL shape, checked with pySHACL |
| A calculated field (`unit_price`) | A SPARQL query or a SHACL rule, or stays in Python |

The route that keeps one source of truth is **LinkML**: write the classes, fields, enums and
rules once in LinkML, and generate the Pydantic models (for the API call), an OWL ontology,
and SHACL shapes from it.

A sketch of `PriceTerm` and its rules, in Turtle:

```turtle
@prefix sun:  <https://sunstone.example/ontology/contract#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .
@prefix sh:   <http://www.w3.org/ns/shacl#> .
@prefix prov: <http://www.w3.org/ns/prov#> .

sun:PriceTerm a owl:Class ;
    rdfs:comment "A price for one service or product: one line of an order form or rate card." .
sun:amount a owl:DatatypeProperty ; rdfs:domain sun:PriceTerm ; rdfs:range xsd:decimal .
sun:quantity a owl:DatatypeProperty ; rdfs:domain sun:PriceTerm ; rdfs:range xsd:decimal .
sun:priceBasis a owl:ObjectProperty ; rdfs:domain sun:PriceTerm ; rdfs:range sun:PriceBasis .
sun:PriceBasis a owl:Class .
sun:UnitPrice a sun:PriceBasis .
sun:TotalPrice a sun:PriceBasis .

# The rules: an amount of zero or more, evidence for every price, and a quantity above zero
# unless the price is per unit.
sun:PriceTermShape a sh:NodeShape ;
    sh:targetClass sun:PriceTerm ;
    sh:property [ sh:path sun:amount ; sh:datatype xsd:decimal ;
                  sh:minCount 1 ; sh:maxCount 1 ; sh:minInclusive 0 ] ;
    sh:property [ sh:path prov:wasDerivedFrom ; sh:minCount 1 ] ;
    sh:or (
        [ sh:property [ sh:path sun:priceBasis ; sh:hasValue sun:UnitPrice ] ]
        [ sh:property [ sh:path sun:quantity ; sh:minCount 1 ; sh:minExclusive 0 ] ]
    ) .
```

Checking an extraction against the shapes would then be: turn the record into an RDF graph
with rdflib, and run `pyshacl.validate(data_graph, shacl_graph=shapes)`. That conversion is
not written yet.
