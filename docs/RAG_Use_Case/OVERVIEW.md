This use case fits well with work you've already done. Your mock company has four AI projects, built to show strong, medium, low and negative value capture, and it already has baseline and holdout data. You'd also noted a gap in it: nobody had written down the use case for each project or the unit of value it was supposed to deliver. Business-case documents fill that gap and give you the RAG practice too.

Here's how I'd set it up.

**Write the facts first, then the documents.** Since the documents will be synthetic, start with a structured answer key. Each row is one claim: project, metric, promised value, unit, baseline, target date, the assumption behind it, and which document and section states it. Then generate the documents from that key. You end up with realistic prose where you know exactly where every fact is, and the same key becomes your test set.

**Give each project several documents, not one.** Retrieval only gets interesting when the answer is spread across documents or changes over time. For each project, use a few of these:
- the original business case (problem, expected benefit, cost, assumptions)
- the approval memo or steering-committee minutes, which might cut the scope or the budget
- a revised business case that lowers or raises a target
- monthly status reports
- a post-implementation review

Also add some rejected proposals that never went ahead. Those test whether retrieval picks the right project rather than a similar-sounding one.

**Tag every chunk with metadata.** A chunk is one searched piece of a document. Give each one a project ID, document type, date and status (draft, approved or superseded). The project ID lets a retrieved promise join to that project's holdout numbers. The date and status let the system tell the current target apart from an old one.

**Write questions that get harder step by step:**
1. **Simple lookup:** "What labor savings did the Customer Support project promise?"
2. **Changed over time:** "What's the current target?" The right answer comes from the revised business case, not the original.
3. **Spread across documents:** "Why was the Finance Operations scope reduced?"
4. **Promise against result:** "Is the Sales project delivering what was promised?" RAG retrieves the promise, and your holdout tool supplies the measured result. This is the demo that shows value realization.
5. **Assumption check:** "The business case assumed 80% of staff would use the tool. Did they?"
6. **Warning signs:** for the negative-value project, "Did any status report flag risks before the results went negative?"
7. **No answer exists:** a question the documents don't cover. The correct response is "not found," not a guess.

**Measure four things separately:**
- whether the right passage was among those retrieved
- whether the answer was correct
- whether each citation pointed to the passage that actually supports the claim
- whether the system said "not found" when it should have

Track the cost per question as well. That split shows whether a failure came from search or from the model.

**Fitting it into Sunstone:** add a search tool and a fetch tool to the MCP server. As we discussed before, they should return passages with the document name, section and date rather than finished answers. The chat model then combines a passage with the output of the holdout-comparison tool and cites both. DuckDB has extensions for vector search and full-text (keyword) search, so you may be able to keep everything in one database. Check their current state before relying on them.

One caveat: about 30 documents would fit in a model's context window without any retrieval. Retrieval only becomes necessary at a larger scale, such as more projects, more rejected proposals, or a longer run of status reports. Thirty documents is fine for practice, but it's worth mentioning if you present it as a portfolio piece.

What would you like next: the answer-key schema and a document plan for the four projects, or a Claude Code prompt that generates the synthetic documents from the answer key?

Below is a proposed answer-key schema. It has five tables. The main idea is to keep **what was promised** separate from **where each promise is written down**. That separation is what lets you score retrieval accurately.

# Schema

## 1. Project

This is one row per AI project, plus the rejected proposals that serve as distractors.

| Field | Meaning |
|---|---|
| project_id | Same ID your existing mock-data CSV files use, so promises join to the holdout data |
| project_name | e.g. "Support reply drafting" |
| division | Sales, Marketing, Customer Support, Engineering, Finance Operations |
| project_status | implemented, rejected, or cancelled |
| designed_value_outcome | strong, medium, low, or negative. This is the result you built the synthetic data to show, kept here so you can check that the documents are consistent with it |

## 2. SourceDocument

This is one row per document you'll generate.

| Field | Meaning |
|---|---|
| document_id | Unique ID |
| project_id | Which project it belongs to |
| document_type | business_case, approval_memo, steering_minutes, revised_business_case, status_report, post_implementation_review, rejected_proposal |
| document_date | Date written. Needed for "what's the current target" questions |
| document_status | draft, approved, or superseded |
| author_role | e.g. "Customer Support director." A role, not a name |
| supersedes_document_id | Filled in when a revised business case replaces an earlier one |

## 3. BusinessCaseClaim (the facts)

This is one row per claim, and each row holds one fact. If a sentence promises two numbers, it becomes two rows.

| Field | Meaning |
|---|---|
| claim_id | Unique ID |
| project_id | Which project |
| claim_type | expected_benefit, cost_estimate, assumption, risk, scope_decision |
| metric_name | e.g. "average handle time" |
| unit | e.g. minutes per ticket, dollars per month |
| baseline_value | The figure before AI, if the claim states one |
| promised_value | The target, or the assumed figure for an assumption |
| target_date | When the promise was due |
| measurement_method | How the document says it will be measured |
| operational_metric_link | The column in your operational data that measures this metric. Leave it empty if nothing measures it, which is itself a realistic finding |
| canonical_text | The claim written once, plainly. Documents can word it differently |
| authoritative_document_id | The document that officially sets this claim |
| superseded_by_claim_id | Filled in when a later claim replaces this one. Following the chain gives the current target |

**Actual results stay out of this table.** They already live in your operational and holdout data. The answer key only records the promise and the link to the metric that measures it, so the comparison is always computed and never hand-written.

## 4. ClaimMention (where each claim appears)

This is one row for each place a claim shows up. A target set in the business case gets repeated in status reports and the review, and retrieving any of those passages should count as finding it.

| Field | Meaning |
|---|---|
| claim_id | Which claim |
| document_id | Which document |
| section_heading | Where in that document |
| wording_style | exact (same number and wording), paraphrased (different wording), or implied (the reader has to infer it). This controls how hard each question is for retrieval |

## 5. EvaluationQuestion

This is your test set.

| Field | Meaning |
|---|---|
| question_id | Unique ID |
| question_text | The question as a user would ask it |
| question_kind | lookup, changed_over_time, cross_document, promise_vs_result, assumption_check, warning_sign, unanswerable |
| required_claim_ids | Claims a correct answer must use. There can be several |
| needs_holdout_data | True when the answer also needs Sunstone's measured results |
| expected_answer | A short reference answer used for grading |
| expect_not_found | True for questions the documents can't answer |

## Example rows (illustrative only)

- **The original claim:** C-014 says the Customer Support project promised average handle time would drop from 12 to 8 minutes by June. Its authoritative document is the original business case.
- **The revision:** C-022 says the target was revised to 10 minutes. It comes from the revised business case, and C-014's superseded_by_claim_id points to it.
- **Where the claim appears:** C-022 shows up exactly in the revised business case, paraphrased in the March status report, and implied in the post-implementation review.
- **A question using it:** "What is the current handle-time target for the support project?" This is a changed_over_time question that requires C-022. The answer "8 minutes" is wrong, because that figure was superseded.

## Three questions before I go further

1. **Project IDs:** what IDs and names do the four projects have in your existing CSV files? I'd like the answer key to reuse them exactly.
2. **Metric names:** which operational metrics does each project's data measure? Those are the values that go in operational_metric_link.
3. **Storage:** would you like the answer key stored as CSV files like your other mock data, as DuckDB tables, or defined as Pydantic models first? Pydantic would match the approach you used for contract extraction.

I'll look for the four projects in your Sunstone notes, past chats and project files, then check your computer for the CSV files themselves.

The folder `docs\RAG_Use_Case` and the `data` folder should hold the exact answers. I'm asking for read-only access to those, plus the source code that defines the metrics.

The project list has changed over time: the newest version of `projects.csv` is larger than the original. I'll read the current files and your RAG overview.

Both answers come from the newest copy of your mock data, generated 7 December (`data\prepared\synthetic\20261207T014033Z`).

## 1. Project IDs and names

| project_id | project_name | Division |
|---|---|---|
| `PRJ-SALES-01` | New Customer Acquisition | Sales (owner), with Marketing |
| `PRJ-SUPPORT-01` | Support Desk | Customer Support |
| `PRJ-ENG-01` | Customer Portal Rebuild | Engineering |
| `PRJ-FINOPS-01` | Month-End Close | Finance Operations |

`projects.csv` now has two more rows: `PRJ-AI-01` (AI training) and `PRJ-AI-02` (Looking after the AI tools). They track staff time spent on AI and have no rows in `tasks.csv`, so I'd leave them out of the answer key.

## 2. Metrics for `operational_metric_link`

**All four projects** share these measures:

| Metric | Link value |
|---|---|
| Hands-on time per task, in hours | `tasks.hands_on_hours` |
| Rework rate | `tasks.needed_rework` |
| Quality score, 1 to 5 (only some tasks are rated) | `tasks.quality_score` |
| Turnaround time | `tasks.completed_at` minus `tasks.created_at` |
| Number of finished tasks | count of `tasks.task_id`, filtered on `tasks.quality_status` |
| Share of tasks where AI was used | `tasks.ai_was_used` |

**Specific to one project:**

| Project | Metric | Link value |
|---|---|---|
| New Customer Acquisition | Win rate | `sales_deals.deal_outcome` |
| New Customer Acquisition | Margin per deal | `sales_deals.deal_margin_usd` |
| New Customer Acquisition | Lead qualification rate | `leads.was_qualified` |
| Support Desk | Customer renewal rate | `customer_subscriptions.renewal_outcome` |
| Customer Portal Rebuild | Defects caught in code review | `defects.was_caught_in_review` |
| Month-End Close | Payment errors caught | `payment_errors.was_caught` |
| Month-End Close | Value of payment errors | `payment_errors.error_amount_usd` |

Overtime and contractor costs (`overtime_and_contractor_spend`) are recorded by division and have no holdout (no-AI comparison) group. Those promises can only be checked against the months before AI.

## Two things to fix in the schema first

**The strong, medium, low and negative labels no longer match the data.** The overview gives each project one designed outcome. The current data instead assigns effects at random to ten use cases. Adding up the generator's savings minus AI cost for each project gives:

| Project | Savings minus AI cost |
|---|---|
| New Customer Acquisition | about $16,200 |
| Month-End Close | about $4,300 |
| Support Desk | about -$1,200 |
| Customer Portal Rebuild | about -$2,800 |

These figures leave out margin from extra deals and renewals, and several of the use-case results are marked "too early to tell". Support Desk was originally the strong project, so documents written to the old labels would contradict your measured results.

**Add a `use_case_id` field to the project claims table.** Use cases within a project can point in opposite directions. In Month-End Close, invoice and expense checking gains about $10,900, while account reconciliation loses about $6,600. The IDs are already in `use_cases.csv`, for example `UC-FIN-01`.

The overview's third question, about storage, is still open. I'd define the tables as Pydantic models and save the rows as CSV, which matches your contract extraction work and your other mock data.