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
prices and names that should not go into Git. Treat the files in `data\raw\` as you would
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
often it is right is to compare it with reviewed answers, as `expected_extraction.json` is for
the sample order form.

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

- **An edit is saved to `expected_extraction.json`** when you leave the field or press Enter.
  Only the edited lines of the file change.
- **An edit that breaks a rule is not saved.** A window gives the rule and how the edit breaks
  it, and the field goes back to its saved value. The rules are the ontology's, the check that
  each quote is in the contract, and that names are not empty.
- **Change fields together** saves several changes to a fact as one edit, for changes that are
  only right together, such as an amount and its quote.
- **Mark as reviewed** writes your name and the date in `case.toml`. Any later change to the
  answer clears them, because the review was of the earlier answer.
- **Accepted wordings** are other names a model may use and still be right. They are saved in
  `case.toml`.
- **A file changed by another program** since the page read it is never overwritten. The page
  reads it again and asks you to repeat the edit.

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

### Measure accuracy

The reviewed answer for the sample is the start of an evaluation set: packets with reviewed
answers, run through the same extraction and compared field by field. That is the LangSmith use
in `info_extraction/SUNSTONE_INFO_EXTRACTION_METHODOLOGIES.md`.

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
