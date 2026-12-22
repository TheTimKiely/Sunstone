# Plan: contracts as part of the cost infrastructure

Status: approved (2026-12-22) with the recommended decisions, without minimum commitments. Phases
are marked in section 9 as they are built.

**The goal.** Contracts become a source of cost data beside the bills, used to **reconcile**,
**verify** and **attribute** what each company pays. This plan designs all of that now (sections 1
to 4), and builds the first part: storing approved contracts, and a dashboard page to add, check
and approve them (sections 5 to 10).

## 1. The questions the design must answer

| Question | Compares | Can be answered |
|---|---|---|
| Were we charged the agreed price? | Contract and bill | After step 4 |
| Are we paying for something no contract covers, or after a contract ended? | Contract and bill | After step 4 |
| Are we paying for everything we committed to, such as 10 seats? | Contract and bill | After step 4, for quantities in the price table. Minimum spend needs the ontology to hold it (decision 1) |
| Does the invoice match the charges? | Bill and invoice | When invoices are loaded. The table exists (`focus_invoice_detail`), and is empty in both companies |
| Which team or use case does a difference belong to? | Bill and allocation | After step 4 |

## 2. How contracts join the cost data

```text
 Contract files ──► approved facts ──► contract lines and dated prices      (built by this plan)
                                                  │
                                                  │  contract match: which charges a line prices
                                                  ▼
 Provider bills ──► fact_cost ───────────► expected cost and difference     (step 4)
                        │                         │
                        ▼                         ▼
                 v_cost_allocated ──────► the same difference by team, project and use case
```

Five rules hold it together:

1. **Charges stay the only record of what was paid.** A contract never adds, changes or removes a
   row in `fact_cost`. Expected cost is a separate figure, labelled as calculated from a contract.
2. **A person approves the link between a contract and the bill.** Names differ: the contract says
   "Model API - Large model, output tokens" per "1M tokens", and the bill says "Output tokens,
   large model" in single tokens. A **contract match** records that link once, with the unit
   conversion. It works like an allocation rule, and every later bill uses it.
3. **Prices have dates.** Each charge is checked against the price in force on its own day.
4. **Attribution comes from the charge, never from the contract.** A difference on a charge belongs
   to the team that `v_cost_allocated` already gives that charge. So the teams' differences add up
   to the total. A difference that belongs to no single charge is shown on its own unallocated
   line.
5. **Every charge gets exactly one result,** so the results add up to the vendor's whole bill:

| Result | Meaning |
|---|---|
| Agrees | Within the tolerance you set |
| Differs | The price or quantity is not what the contract says |
| No contract price | No contract line covers this charge |
| Outside the contract's dates | Charged before it began or after it ended |
| Cannot be checked | The bill has no quantity, or uses another currency or unit. Never shown as "agrees" |

A contract line with no charges at all is reported too.

## 3. The test: Kestrel's bill against its fictional contract

The sample order form and its Amendment 1 are from the same fictional vendor as Kestrel's bill. I
put both into the tables below as typed-in values and compared them with all 2,690 of that vendor's
charges, May to November 2026. Everything here is synthetic data, and nothing was saved.

| Check | Result |
|---|---|
| Charges matched to a contract line | 2,690 of 2,690, once each |
| Seats | 10 seats and $440.00 a month, as the contract says |
| Against the order form alone | Model usage agrees every month, to less than $0.0001 |
| Against the order form **and the amendment** | **The bill is $294.17 too high** |

The amendment cut one price from $15 to $12 per million tokens from 1 October. The bill kept
charging $15: $149.59 too much in October and $144.57 in November. Working it out by hand gives the
same total: 98,055,892 tokens × $3 ÷ 1,000,000 = $294.17.

By team it is Sales $165.23, Marketing $58.19, Support $47.10, Engineering $15.75 and Finance
Operations $7.90, which adds up to the $294.17.

**What the test changed.** The first version of this plan kept prices only inside one block of
JSON. That would not have supported this check:

| Finding | What the tables now do |
|---|---|
| Without the date of the price change, the overcharge is invisible, or every earlier month looks wrong | Every price has a first day and an end |
| A match must survive an amendment | A **contract line** (the thing priced) is kept apart from its **prices**, and matches attach to the line |
| Standard ($40) and Developer ($60) seats have the same description on the bill | One match can cover several lines. The group's total is checked, not each seat |
| Tiny differences come from the vendor's own rounding | A tolerance is needed, and it is yours to set (section 4) |
| OnRamp's Anthropic charges have no quantity | "Cannot be checked" is its own result |
| A restated bill can give a charge a new ID | Results are kept per contract line and month, never by charge ID |

## 4. Step 4's tables, designed now and built later

They attach to this plan's tables without changing them.

| Table | One row per | Holds |
|---|---|---|
| `contract_match` | Link between a contract and the bill | The charges it covers (provider, service, SKU, description, billing account), priority, how many billed units make one contract unit (such as 1,000,000), whether to multiply by the billed or the contracted quantity, and who approved it |
| `contract_match_line` | Contract line in a match | Usually one. Several when the bill cannot tell them apart |
| `contract_check` | Match and billing month | Charged, expected, difference, result, the contract version used, the provenance event, and a person's explanation of a difference |

When two matches fit a charge, the lowest priority number wins, as with allocation rules, so no
charge is counted twice. An open month is checked again whenever its bill is reloaded. A month
someone has signed off is kept, and is flagged if its bill changes afterwards.

**Later sources fit the same way:** minimum commitments (using the names of the FOCUS Contract
Commitment dataset), invoices, and the FOCUS `ContractApplied` column when a provider fills it in.

**Financial decisions needed before step 4, not now:**

| Question | Recommendation |
|---|---|
| Which cost is checked against a contract price? | **ContractedCost**: FOCUS defines it as the negotiated price times the quantity, before commitment discounts. BilledCost is for comparing with invoices |
| How large a difference still counts as agreeing? | Start with one cent per contract line and month, then review it on real bills |
| Credits, taxes and corrections? | List them beside the check, never inside it. A credit must not hide an overcharge |

## 5. What this plan builds

1. Open **Contracts** in the dashboard and drop in a contract's files.
2. Pick a model and click **Read the contract**.
3. Check each fact beside the contract, with its words highlighted and its line number shown.
4. Correct anything, enter your name and click **Approve**.
5. See the answer in one sentence: "You have 3 approved contracts. The next to end is Example AI
   Vendor, on 30 April 2027."

### Decisions for you

| # | Question | Recommendation |
|---|---|---|
| 1 | May the ontology hold price dates now? You asked to leave it alone. | **Yes: two optional fields, a price's first and last day**, empty when the price holds for the whole contract. Without them a person must type the dates by hand. **Decide before reviewing more test cases:** only one is reviewed today, and any field added later means going back over every reviewed case. Minimum commitments can be added in the same change, or left for later. |
| 2 | Where does the contract's text live? | **In the company's database, with the original file in the install's folder.** The dashboard reads only PostgreSQL. Line numbers also stay right, because they are counted in the exact text the model read. |
| 3 | May the page send contracts to the Claude API? | **Yes, and say so beside the model's name.** A private contract can stay on your own server instead. |
| 4 | What happens when an approved contract is changed or amended? | **A new draft is made, and the approved one stays in force until the draft is approved.** Old versions are kept, so an old result can still be explained. |
| 5 | Can a contract be removed? | **Only if it was never approved**, such as a wrong file. |
| 6 | Who is the approver? | **The name typed on the page.** There are no logins, so this is a record, not proof. |

## 6. The tables built now

`sql/018_contracts.sql` adds five tables. No existing table changes, except that `ingestion_batch`
accepts a new kind of data, `contract`.

```text
vendor_contract              one row per contract
  ├── contract_document      one row per file: its text, page by page
  ├── contract_facts         one row per version of the facts, with every quote (the evidence)
  ├── contract_line          one row per thing priced, kept across versions and amendments
  └── contract_price         one row per price, with its dates (used in calculations)
```

```sql
CREATE TABLE vendor_contract (
    contract_id uuid PRIMARY KEY,
    added_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE contract_document (
    contract_id uuid NOT NULL REFERENCES vendor_contract(contract_id),
    document_file text NOT NULL,              -- the file name, which every quote gives
    position integer NOT NULL CHECK (position > 0),  -- the order added; an amendment comes later
    page_texts text[] NOT NULL CHECK (cardinality(page_texts) > 0),
    -- The file's SHA-256 and load time are in ingestion_batch.
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    PRIMARY KEY (contract_id, document_file),
    UNIQUE (contract_id, position)
);

CREATE TABLE contract_facts (
    contract_id uuid NOT NULL REFERENCES vendor_contract(contract_id),
    version integer NOT NULL CHECK (version > 0),
    status text NOT NULL CHECK (status IN ('draft', 'approved', 'replaced')),
    documents_read integer NOT NULL CHECK (documents_read > 0),  -- positions 1 to this number
    facts jsonb NOT NULL,                     -- the facts, with any corrections
    ontology_version text NOT NULL,
    focus_version text NOT NULL,
    revision integer NOT NULL DEFAULT 1,      -- goes up with each edit, to catch two people editing
    -- The model's reading. Empty for a version that began as a copy of an approved one.
    model text,
    model_facts jsonb,                        -- as the model wrote them; never changed
    extracted_at timestamptz,
    draft_event_id uuid,                      -- the provenance event of the reading
    approved_by text CHECK (length(btrim(approved_by)) > 0),
    approved_at timestamptz,
    approval_event_id uuid,
    PRIMARY KEY (contract_id, version),
    CHECK (num_nulls(model, model_facts, extracted_at, draft_event_id) IN (0, 4)),
    CHECK (num_nulls(approved_by, approved_at, approval_event_id)
           = CASE WHEN status = 'draft' THEN 3 ELSE 0 END)
);
-- At most one draft and one approved version per contract.
CREATE UNIQUE INDEX contract_facts_one_draft ON contract_facts(contract_id) WHERE status = 'draft';
CREATE UNIQUE INDEX contract_facts_one_approved ON contract_facts(contract_id) WHERE status = 'approved';

CREATE TABLE contract_line (
    contract_line_id uuid PRIMARY KEY,
    contract_id uuid NOT NULL REFERENCES vendor_contract(contract_id),
    line_name text NOT NULL CHECK (length(btrim(line_name)) > 0),
    UNIQUE (contract_id, line_name),
    UNIQUE (contract_id, contract_line_id)    -- so a price cannot name another contract's line
);

CREATE TABLE contract_price (
    contract_id uuid NOT NULL,
    version integer NOT NULL,
    price_position integer NOT NULL CHECK (price_position >= 0),  -- its place in facts.price_terms
    contract_line_id uuid NOT NULL,
    price_type text NOT NULL CHECK (price_type IN ('contracted', 'list')),
    price_basis text NOT NULL CHECK (price_basis IN ('unit_price', 'total_price')),
    amount numeric NOT NULL CHECK (amount >= 0),                  -- as written, never rounded
    billing_currency text NOT NULL CHECK (billing_currency ~ '^[A-Z]{3}$'),
    pricing_unit text NOT NULL,
    quantity numeric,                         -- empty: nothing is bought up front
    effective_from date,                      -- UTC day. Empty: the contract does not say
    effective_to date,                        -- UTC day, not included. Empty: no end is stated
    PRIMARY KEY (contract_id, version, price_position),
    FOREIGN KEY (contract_id, version) REFERENCES contract_facts(contract_id, version),
    FOREIGN KEY (contract_id, contract_line_id)
        REFERENCES contract_line(contract_id, contract_line_id),
    CHECK (effective_to > effective_from),
    CHECK (price_basis = 'unit_price' OR quantity > 0)
);
CREATE INDEX ix_contract_price_line ON contract_price(contract_line_id, effective_from);
```

Each table and column also gets a comment, as the other tables have.

**Why prices are stored twice.** `contract_facts` is the evidence: what the contract says, with its
quotes, exactly as approved. `contract_price` is the same prices in a form SQL can calculate with
and other tables can point to. Approving writes both in one transaction, nothing edits
`contract_price` by hand, and a test checks that they agree. `price_position` leads from any price
back to its quote, document, page and line.

**Checked when approving:** a line may not have two contracted prices in force on the same day. If
it would, the page asks which dates each one covers.

**An amendment** is a document added to the same contract. The model reads the whole packet again,
the lines carry over by name, and the new price starts on its own date. When a name has changed,
the page asks whether it is the same line.

## 7. The page

**Top:** the one-sentence answer, then "1 contract is waiting for your check" when that is true.

**List:** one row per contract, soonest end date first.

| Column | Shows |
|---|---|
| Vendor | The vendor's name. Until a model has read the contract, its file names |
| Status | Not read yet, Needs your check, Approved, or Approved with changes waiting |
| Ends | The last day, or "Not stated in the contract" |
| Checked | "By Tim Kiely on 22 December 2026" |

**One contract:** the facts on the left and the contract on the right, as in the answer editor.
Selecting a fact highlights its words. An approved contract is read-only until you click
**Change** or **Add an amendment**.

**When something goes wrong:**

| Case | What happens |
|---|---|
| The model fails or its answer breaks a rule | The contract stays as "Not read yet", with the reason. You can try again or pick another model. |
| A scanned PDF with no text | It is refused before anything is saved, with the reason. |
| The same files are added twice | The page opens the contract you already have. |
| Two people edit the same draft | The second save is refused, and the page shows the newer version. |
| No model can be reached | You can still view contracts. The page says what to set up. |

**Rules it keeps**

- Only approved facts count. Drafts have no rows in `contract_price`.
- No total of contract values: contracts differ in length, currency and what they cover.
- Amounts are shown as written, with their currency, unit and quantity.
- Provenance events record the file loaded, each model call with its tokens, the draft and the
  approval. Logs hold file names, sizes and checksums, never the contract's text or prices.
- Files go in the install's own `data\raw\contracts\<contract id>\`, which git ignores.

## 8. How it is built

| Part | Where | What |
|---|---|---|
| Tables | `sql/018_contracts.sql` | Section 6 |
| Storing | `src/sunstone/stored_contracts.py` (new) | Add, read with a model, save an edit, approve, start a change, add an amendment, remove. No Streamlit in it |
| Choosing a model | `src/sunstone/extraction_models.py` (new) | `available_models` and `model_client`, moved from `answer_draft.py` |
| Editing rules | `src/sunstone/contract_fact_rules.py` (new) | The rules in `answer_rules.py` that apply to any contract, moved. The wording rules stay with the evaluations |
| Recording model calls | `src/sunstone/recorded_model_calls.py` | Moved out of `contract_evaluation/` |
| Shared screen parts | `src/workloads/contract_review/` (new) | The highlighted contract and the fact fields, moved from the answer editor and used by both apps |
| The page | `metrics_dashboard/app_pages/contracts.py` (new) | Section 7 |

**The largest job is the shared screen parts.** The answer editor is one 1,120-line file whose
fields save straight to a case's files. They must be separated from that saving before a second
app can use them. The alternative, copying them, would leave two copies to keep in step.

**One new setting.** Models on your own server are found today through `[contract_evaluation]` in
`config.toml`. A company's install should not need evaluation settings, so the server's address
gets its own optional section, `[contract_reading]`. Claude needs only `ANTHROPIC_API_KEY`.

## 9. Phases

Each phase is one commit, and leaves everything working.

| Phase | What | Done when |
|---|---|---|
| 0 (done) | Get GitHub's checks running again (section 10) | The run is green, with the database tests included |
| 1 (done) | Price dates in the ontology, if you agree to decision 1 | The CASE-001 answer is still valid unchanged. Accuracy is measured again, because the instructions changed |
| 2 (done) | Move the shared code. Nothing behaves differently | The editor's 15 tests and the 16 drafting tests pass, with only their imports and patched names changed |
| 3 (done) | The tables and `stored_contracts.py` | The database tests below pass on GitHub |
| 4 (done) | The Contracts page | The page tests pass, and a live try works on Kestrel with the fictional order form and its amendment |
| 5 (done) | Guides: `DASHBOARD.md`, `HOW_TO_READ_THE_DASHBOARD.md`, `CONTRACT_EXTRACTION.md`, the glossary | They match what was built |

### Tests, written first

- Adding the same files twice gives one contract.
- A failed reading saves no facts, and a draft has no rows in `contract_price`.
- Approving a change replaces the old version, and the old version and its prices are still there.
- `contract_price` holds exactly the approved facts' prices, each leading back to its quote.
- After Amendment 1, the large model's output line keeps its ID, and has $15.00 until 30 September
  and $12.00 from 1 October 2026.
- Two contracted prices for one line on the same day are refused.
- An edit based on an old revision is refused, and an approved contract cannot be removed.
- **The reconciliation in section 3 gives $294.17 from the real tables**, on a small made-up bill
  with the same prices and dates. This proves that step 4 can be built on them.
- `fact_cost` has the same rows and totals before and after an approval.
- The page works for a company that has only bills, with no operations data.

## 10. Before starting

**GitHub has not run the tests since 19 December.** The last six pushes stopped at the formatting
check, so the tests after it were skipped. The database tests run only there: this computer has no
test database.

- Formatting: 5 files need reformatting (4 in `mcp_server/`, and `tests/test_cli.py`).
- Lint, the next check: 19 problems in 8 older files would stop it next.
- The tests themselves may then show failures nobody has seen yet.

**After building, for each install:** run `sunstone db init`, then restart the dashboard.

- **Kestrel** has a Claude key.
- **OnRamp** has no `ANTHROPIC_API_KEY` and no address for a model server, so it needs one of the
  two before it can read a contract.

**If you later let an AI model run its own SQL** (`SUNSTONE_MCP_DATABASE_URL`), the setup in
`MCP_SERVER.md` lets it read every table, including contract text. Neither install uses that today.

## 11. Limits

**Kinds of pricing the design does not cover yet.** Each needs the ontology to hold it first:

| Kind | Example | Where it would go |
|---|---|---|
| Percentage discounts | "12% off list price", common in large cloud agreements | A new price basis, checked against ListCost |
| Volume tiers | A lower price after the first million | A quantity range on each price |
| Minimum spend | "At least $6,000 over the term" | Its own table, with FOCUS commitment names |
| Renewal and notice dates | "60 days' notice" | Beside the contract period |

**How much each company could check today**

| Bill | Price check |
|---|---|
| Kestrel, all vendors | Yes: every charge has a quantity and a unit |
| OnRamp, Google Cloud | Yes: every charge has a quantity and the provider's own contracted price |
| OnRamp, AWS | Yes: every usage charge has a quantity and the provider's own contracted price. The other charges are credits, listed beside the check |
| OnRamp, OpenAI | For most charges, which have a quantity in tokens. Some have a quantity of zero, and cannot be checked |
| OnRamp, Anthropic | Not from the bill alone, which has no quantities. The usage data would have to be joined first |

**Not included in this plan:** step 4 itself, the admin app (step 3), contracts in the MCP server's
answers, logins, and reading scanned PDFs.

## 12. What has been checked

- Section 3's test ran on Kestrel's database in a read-only session, with the contract lines, prices
  and matches typed into the query instead of stored.
- PostgreSQL parsed the table definitions and found no syntax errors.
- The tables' rules are tested on GitHub's PostgreSQL, and the tables exist on Kestrel. OnRamp does
  not have them yet.
- On Kestrel, Claude read the fictional order form and its amendment, and both were approved on the
  page. Section 3's test on those stored prices gave the same $294.17. Only the match between bill
  descriptions and contract lines was typed into the query: step 4 stores it.
- Not tested: a real contract against a real bill.
