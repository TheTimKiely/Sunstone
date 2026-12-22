SET search_path TO sunstone, public;

-- The company's contracts: their text, what each one says, and their prices with the days each
-- price covers (src/sunstone/stored_contracts.py). Design: docs/contracts_page_plan.md.
-- contract_facts is the evidence, with every quote. contract_price holds the approved prices again,
-- as typed columns a bill can be checked against.

ALTER TABLE ingestion_batch DROP CONSTRAINT ingestion_batch_domain_check;
ALTER TABLE ingestion_batch ADD CONSTRAINT ingestion_batch_domain_check CHECK (
    domain IN (
        'usage',
        'cost',
        'labor',
        'billing_period',
        'contract_commitment',
        'invoice_detail',
        'provider_usage_metric',
        'operations',
        'evaluation',
        'contract'
    )
);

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
    revision integer NOT NULL DEFAULT 1,      -- goes up with each edit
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
CREATE UNIQUE INDEX contract_facts_one_draft ON contract_facts(contract_id)
    WHERE status = 'draft';
CREATE UNIQUE INDEX contract_facts_one_approved ON contract_facts(contract_id)
    WHERE status = 'approved';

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

COMMENT ON TABLE vendor_contract IS
'One row per contract with a vendor. What it says is in contract_facts, its files are in contract_document. A contract counts only once a person has approved its facts: join contract_facts with status = ''approved''.';
COMMENT ON COLUMN vendor_contract.contract_id IS
'The contract''s ID. Its files are in data/raw/contracts/<contract_id>/ of the install.';
COMMENT ON COLUMN vendor_contract.added_at IS
'When its first files were added.';

COMMENT ON TABLE contract_document IS
'One row per file of a contract, with its text. An amendment is a later file of the same contract. The text is confidential: do not repeat it at length.';
COMMENT ON COLUMN contract_document.contract_id IS
'The contract the file belongs to.';
COMMENT ON COLUMN contract_document.document_file IS
'The file name. Every quote in contract_facts names one.';
COMMENT ON COLUMN contract_document.position IS
'The order the files were added, from 1. contract_facts.documents_read counts them.';
COMMENT ON COLUMN contract_document.page_texts IS
'The text of each page, exactly as the model read it. Quotes and line numbers refer to this text.';
COMMENT ON COLUMN contract_document.ingestion_batch_id IS
'The load. ingestion_batch.source_sha256 is the file''s SHA-256.';

COMMENT ON TABLE contract_facts IS
'One row per version of what a contract says: its vendor, period, billing terms and prices, each with the quotes that show it. Only the version with status ''approved'' counts. A draft is a model''s reading that nobody has approved yet.';
COMMENT ON COLUMN contract_facts.contract_id IS
'The contract the facts are about.';
COMMENT ON COLUMN contract_facts.version IS
'1 for the first version. A change or an amendment makes the next one.';
COMMENT ON COLUMN contract_facts.status IS
'draft (waiting for a person), approved (in force now) or replaced (approved once, and replaced by a later version).';
COMMENT ON COLUMN contract_facts.documents_read IS
'How many of the contract''s files these facts cover: positions 1 to this number.';
COMMENT ON COLUMN contract_facts.facts IS
'The facts as JSON, with any corrections a person made. The shape is ContractExtraction in src/sunstone/contract_ontology.py. Never changed after approval.';
COMMENT ON COLUMN contract_facts.ontology_version IS
'The version of contract_ontology.py the facts were written with.';
COMMENT ON COLUMN contract_facts.focus_version IS
'The FOCUS version whose terms the facts use.';
COMMENT ON COLUMN contract_facts.revision IS
'Goes up with every change to the draft, so that two people cannot overwrite each other.';
COMMENT ON COLUMN contract_facts.model IS
'The model that read the contract. Empty: this version began as a copy of an approved one.';
COMMENT ON COLUMN contract_facts.model_facts IS
'The facts as the model wrote them, before any correction. Never changed.';
COMMENT ON COLUMN contract_facts.extracted_at IS
'When the model finished reading.';
COMMENT ON COLUMN contract_facts.draft_event_id IS
'The provenance event of the reading. Its inputs are the calls to the model.';
COMMENT ON COLUMN contract_facts.approved_by IS
'The name typed by the person who approved it. There are no logins, so this is a record, not proof.';
COMMENT ON COLUMN contract_facts.approved_at IS
'When it was approved.';
COMMENT ON COLUMN contract_facts.approval_event_id IS
'The provenance event of the approval, which wrote contract_price.';

COMMENT ON TABLE contract_line IS
'One row per thing a contract prices, such as one model''s output tokens. It keeps its ID when an amendment changes the price or the name, so other tables can point to it.';
COMMENT ON COLUMN contract_line.contract_line_id IS
'The line''s ID, the same in every version.';
COMMENT ON COLUMN contract_line.contract_id IS
'The contract that prices it.';
COMMENT ON COLUMN contract_line.line_name IS
'The service name when the line was first approved. A later version may word it differently: see that version''s facts.';

COMMENT ON TABLE contract_price IS
'One row per price of an approved version of a contract, with the days it covers. Written when a person approves, never edited. For the prices in force, join contract_facts on contract_id and version with status = ''approved'': replaced versions keep their prices here. These are contract prices, not charges: what was billed is in fact_cost. Never add amounts together: they are per unit, and units and currencies differ.';
COMMENT ON COLUMN contract_price.contract_id IS
'The contract that states the price.';
COMMENT ON COLUMN contract_price.version IS
'The version of contract_facts that states it.';
COMMENT ON COLUMN contract_price.price_position IS
'The price''s place in facts.price_terms, from 0. It leads to the quotes, document and page.';
COMMENT ON COLUMN contract_price.contract_line_id IS
'What is priced.';
COMMENT ON COLUMN contract_price.price_type IS
'contracted (what this customer pays) or list (the public price, shown for comparison).';
COMMENT ON COLUMN contract_price.price_basis IS
'unit_price (amount pays for one pricing_unit) or total_price (amount pays for the whole quantity).';
COMMENT ON COLUMN contract_price.amount IS
'The amount as written in the contract, never rounded or converted.';
COMMENT ON COLUMN contract_price.billing_currency IS
'FOCUS BillingCurrency: the amount''s ISO 4217 code.';
COMMENT ON COLUMN contract_price.pricing_unit IS
'FOCUS PricingUnit: what one unit is, as the contract words it, such as 1M tokens. A bill may count in other units.';
COMMENT ON COLUMN contract_price.quantity IS
'How many units the contract buys. Empty: nothing is bought up front.';
COMMENT ON COLUMN contract_price.effective_from IS
'The first day the price covers, a UTC day. Empty: the contract does not say.';
COMMENT ON COLUMN contract_price.effective_to IS
'The day after the last day the price covers, a UTC day. Empty: the contract states no end.';
