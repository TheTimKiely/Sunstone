SET search_path TO sunstone, public;

-- Evaluation runs of contract extraction (`sunstone contract evaluate`), loaded by
-- `sunstone contract evaluate` and `sunstone contract eval-load`
-- (src/sunstone/contract_evaluation/stored_runs.py). One eval_run per run, and one
-- fact_evaluation row per contract per repetition.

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
        'evaluation'
    )
);

CREATE TABLE eval_run (
    eval_run_id text PRIMARY KEY,                -- also the run_id of its provenance events
    use_case_id text NOT NULL REFERENCES dim_use_case(use_case_id),
    workload_id text NOT NULL REFERENCES dim_ai_workload(workload_id),
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN ('complete', 'partial')),
    stopped_because text,
    model_id text NOT NULL,
    model_settings jsonb NOT NULL,
    judge_settings jsonb,
    instructions_sha256 text NOT NULL CHECK (instructions_sha256 ~ '^[0-9a-f]{64}$'),
    instructions text,
    answer_schema_sha256 text NOT NULL CHECK (answer_schema_sha256 ~ '^[0-9a-f]{64}$'),
    answer_schema json,                          -- json, not jsonb, so its checksum still holds
    ontology_version text NOT NULL,
    git_commit text NOT NULL,
    git_has_uncommitted_changes boolean NOT NULL,
    repetitions integer NOT NULL CHECK (repetitions > 0),
    case_count integer NOT NULL CHECK (case_count > 0),
    token_prices jsonb NOT NULL,
    summary_when_run jsonb NOT NULL,
    outside_trend_because text CHECK (length(btrim(outside_trend_because)) > 0),
    ingestion_batch_id uuid NOT NULL REFERENCES ingestion_batch(ingestion_batch_id),
    CHECK (finished_at >= started_at),
    CHECK ((status = 'partial') = (stopped_because IS NOT NULL))
);

ALTER TABLE fact_evaluation
    ADD COLUMN eval_run_id text REFERENCES eval_run(eval_run_id),
    ADD COLUMN case_id text,
    ADD COLUMN repetition integer CHECK (repetition > 0),
    ADD COLUMN outcome text CHECK (outcome IN ('accepted', 'refused', 'cut_off', 'declined',
                                               'did_not_fit', 'call_failed', 'judge_failed')),
    ADD COLUMN error_message text,
    ADD COLUMN contract_source text,
    ADD COLUMN contract_sha256 jsonb,
    ADD COLUMN attempts integer CHECK (attempts >= 0),
    ADD COLUMN input_tokens bigint CHECK (input_tokens >= 0),
    ADD COLUMN cache_write_tokens bigint CHECK (cache_write_tokens >= 0),
    ADD COLUMN cache_read_tokens bigint CHECK (cache_read_tokens >= 0),
    ADD COLUMN output_tokens bigint CHECK (output_tokens >= 0),
    ADD COLUMN model_seconds numeric(12,3) CHECK (model_seconds >= 0),
    ADD COLUMN calculated_cost_usd numeric CHECK (calculated_cost_usd >= 0),
    ADD COLUMN cost_evidence_class text CHECK (cost_evidence_class = 'CALCULATED'),
    ADD COLUMN extraction jsonb,
    ADD COLUMN correct_fields integer CHECK (correct_fields BETWEEN 0 AND fields),
    ADD COLUMN fields integer CHECK (fields > 0),
    ADD COLUMN correct_fields_by_exact_wording integer
        CHECK (correct_fields_by_exact_wording BETWEEN 0 AND fields_by_exact_wording),
    ADD COLUMN fields_by_exact_wording integer CHECK (fields_by_exact_wording > 0),
    ADD COLUMN field_scores jsonb,
    ADD COLUMN wording_meanings jsonb,
    ADD COLUMN correct_fields_when_run integer CHECK (correct_fields_when_run BETWEEN 0 AND fields_when_run),
    ADD COLUMN fields_when_run integer CHECK (fields_when_run > 0),
    ADD COLUMN not_comparable_because text CHECK (length(btrim(not_comparable_because)) > 0),
    ADD COLUMN score_event_id uuid,
    ADD COLUMN score_event_id_when_run uuid,
    ADD COLUMN ingestion_batch_id uuid REFERENCES ingestion_batch(ingestion_batch_id),
    ADD CONSTRAINT fact_evaluation_run_case_repetition UNIQUE (eval_run_id, case_id, repetition),
    ADD CONSTRAINT fact_evaluation_of_a_run_is_complete CHECK (
        eval_run_id IS NULL
        OR (case_id IS NOT NULL AND repetition IS NOT NULL AND outcome IS NOT NULL
            AND contract_sha256 IS NOT NULL AND attempts IS NOT NULL
            AND ingestion_batch_id IS NOT NULL)
    ),
    ADD CONSTRAINT fact_evaluation_score_is_whole CHECK (
        (correct_fields IS NULL) = (fields IS NULL)
        AND (field_scores IS NULL) = (fields IS NULL)
        AND (correct_fields_when_run IS NULL) = (fields_when_run IS NULL)
    );

CREATE INDEX ix_evaluation_ingestion_batch ON fact_evaluation(ingestion_batch_id);

COMMENT ON TABLE eval_run IS
'One row per evaluation run: a model extracted reviewed contracts, and each answer was scored against the reviewed answer. The measurements are real, whatever the contracts are: fact_evaluation.contract_source says whether a contract is made up.';
COMMENT ON COLUMN eval_run.model_settings IS
'What identifies the exact model and its settings, such as its effort or its build.';
COMMENT ON COLUMN eval_run.judge_settings IS
'The model that decided what differently worded names and units mean when the run was made. Empty: none was used.';
COMMENT ON COLUMN eval_run.instructions IS
'The exact instructions the model was sent. Empty when the run did not save them and they have changed since; instructions_sha256 still identifies them.';
COMMENT ON COLUMN eval_run.token_prices IS
'The price table the calculated costs used, with where and when each price was read. Empty for a model with no API charge.';
COMMENT ON COLUMN eval_run.summary_when_run IS
'The run''s own totals, as run.json gave them. Current figures come from fact_evaluation.';
COMMENT ON COLUMN eval_run.outside_trend_because IS
'Why a person left this run out of the accuracy trend. Empty: it is not left out by a person.';

COMMENT ON TABLE fact_evaluation IS
'Quality evaluations of AI output: one row per contract per repetition of an evaluation run (eval_run_id). score is the share of fields correct by meaning, under the reviewed answers and rulings of evaluated_at; every load scores the stored answers again. Not a value or cost figure: calculated_cost_usd is tokens times a price table, never a billed amount, and is not in fact_cost.';
COMMENT ON COLUMN fact_evaluation.score IS
'correct_fields divided by fields, rounded to 6 places. Use the two counts for exact figures. Empty when the model was not measured, such as a failed call.';
COMMENT ON COLUMN fact_evaluation.passed IS
'Whether every field is correct.';
COMMENT ON COLUMN fact_evaluation.outcome IS
'accepted (obeyed every rule; fields may still be wrong), refused, cut_off or declined (scored with every field missing), or did_not_fit, call_failed or judge_failed (not scored when run).';
COMMENT ON COLUMN fact_evaluation.contract_source IS
'Where the contract comes from, in the words of its case.toml, such as whether it is fictional.';
COMMENT ON COLUMN fact_evaluation.contract_sha256 IS
'The SHA-256 of each contract file as the model read it, by file name.';
COMMENT ON COLUMN fact_evaluation.calculated_cost_usd IS
'Tokens times eval_run.token_prices, unrounded. Never a billed amount. Empty when a token count was not reported.';
COMMENT ON COLUMN fact_evaluation.correct_fields_when_run IS
'Correct fields as first scored, before any later ruling or change to the reviewed answer. Never changed.';
COMMENT ON COLUMN fact_evaluation.not_comparable_because IS
'Why this answer can no longer be scored against today''s case, such as a changed contract file. Its last score is kept, and the trend leaves it out.';
COMMENT ON COLUMN fact_evaluation.score_event_id IS
'The provenance event that calculated the current score. score_event_id_when_run is the first one, whose inputs lead back to the model call and the contract''s SHA-256.';
