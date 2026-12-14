# Findings: questions answered by an AI model, checked by an ontology

`sunstone finding ask` answers one question from Sunstone's data with the Claude API, and
returns the answer only when it obeys the **finding ontology**: the rules every AI-written
answer must follow. A finding that still breaks a rule after three tries is refused, never
shown.

## What it does

```text
finding request (.toml)          you write the question and the SQL that answers it
        │
        ▼
run each query as the read-only role (read_only_query.py)
        │   rows, plus the notes on the tables each query read
        ▼
Claude API, with the ontology's JSON Schema     structured outputs: the answer has this shape
        │
        ▼
check the rules (finding_ontology.py)  and  check every observed number is in its query's results
        │                                              │
        └──── any problem goes back to the model ◄─────┘   (up to 3 attempts)
        ▼
the finding, as JSON
```

The model never writes or runs SQL here. You write and review the queries; the model reads
their results and writes the answer.

## The ontology

`src/sunstone/finding_ontology.py` defines what a finding contains and the rules it obeys:

| Part | What it is | Rules it enforces |
| --- | --- | --- |
| `Finding` | The answer: whether the data can answer the question, the answer in plain English, rows left out, confidence, what would settle it | If the data cannot answer the question, no comparison may be called conclusive or causal |
| `Figure` | One number, with its unit, record count, evidence class and the query it came from | Money needs a cost type and a currency; a calculated figure says how; a modeled figure lists its assumptions |
| `Comparison` | Two groups compared on one measure | An effect only when the groups were assigned at random; a group under 30 records is "too few to tell" |
| `CostType`, `EvidenceClass`, `GroupAssignment`, `Confidence` | The allowed values | Nothing else is accepted |

Two layers enforce it. The **schema** (the shape and the allowed values) goes to the Claude API
with the request, so the answer cannot have any other shape. The **rules** that link fields
together cannot be written in a schema, so validators check them when the answer arrives.
`finding_client.py` adds one more check: every observed number must appear in the results of
the query it names, so no number is invented. The call to the API, the checks and the attempts
are in `structured_answers.py`, which contract extraction
([Contract extraction](CONTRACT_EXTRACTION.md)) shares.

## Set it up

1. `pip install -e ".[ai]"`
2. Put your Anthropic API key in `.env` (not committed): `ANTHROPIC_API_KEY=...`
3. Create the read-only role and set `SUNSTONE_MCP_DATABASE_URL`, as in
   [the MCP server guide](MCP_SERVER.md), section 2.
4. `sunstone db init`, so the table descriptions (`sql/015`) are in your database.

## Run the example

```powershell
sunstone finding ask docs\examples\finding_request_cheaper_model.toml --output finding.json
```

The finding prints as JSON; `--output` also saves it. The log (console and `logs/sunstone.log`)
shows each query's rows, what was sent to the Claude API and its size, the tokens used, and
every rule the model broke and had to fix.

The example asks whether the AI tools could use the small model without hurting quality. Its
second query is there on purpose: in the example company, rework is 13.9% for tasks done
with the large model and 14.0% with the small one, and the notes on `fact_ai_usage` say the
model is chosen at random and cannot show whether it affects quality. A good finding reports
the cost difference and says the quality question cannot be answered from this data.

## Write your own request

Copy the example and change it:

```toml
question = "Your question, in plain words."

[[queries]]
name = "snake_case_name"            # figures name the query their numbers came from
purpose = "What this query shows."
sql = """
SELECT ...                          -- one SELECT; it runs as the read-only role
"""
```

Aggregate in SQL (SUM, GROUP BY): at most 500 rows of each query reach the model, and the
model must not add up amounts in different currencies itself.

## What it cannot do

The checks catch an answer that is malformed, overreaches its evidence, or uses a number that
is not in the results. They cannot catch a wrong interpretation that obeys every rule, or a
query that asks the wrong question. Read the finding's `rows_left_out` and
`why_or_why_not`, and check the queries, before acting on it.
