**Yes. There are existing Python packages and published architectures for this.** The terms you want are **ontology-guided information extraction**, **source grounding**, **constraint validation**, and **extraction evaluation**.

The closest package to your literal description is **OntoGPT**. For Sunstone—and your goal of exercising LangChain and LangSmith—I would use a small, versioned domain model, schema-guided extraction, explicit evidence checks, and evaluations against reviewed reference answers.

The important design distinction is this: **checking whether an extracted record is acceptable and measuring whether the extractor is accurate are separate jobs.** A useful implementation does both.

## 1. The strongest existing implementations I found

### OntoGPT: the closest ontology-guided Python package

**[OntoGPT repository](https://github.com/monarch-initiative/ontogpt)**  
**[How extraction and term validation work](https://github.com/monarch-initiative/ontogpt/blob/main/docs/operation.md)**

OntoGPT implements **SPIRES—Structured Prompt Interrogation and Recursive Extraction of Semantics**. You provide text and a **LinkML schema** describing the entities, properties, and relationships to extract. It uses that schema to construct prompts, recursively extract information, and map extracted names to identifiers through configured ontology annotators. [GitHub](https://github.com/monarch-initiative/ontogpt/blob/main/docs/operation.md?utm_source=chatgpt.com)

It also has a concrete post-extraction validation step. Its current documentation describes checking whether an ontology identifier exists, whether it is obsolete, and whether the extracted label matches the identifier’s label or synonyms. Results include explicit validation statuses; checks can be skipped when no suitable ontology adapter exists. [GitHub](https://github.com/monarch-initiative/ontogpt/blob/main/docs/operation.md?utm_source=chatgpt.com)

**Why it matters for your idea:** This is an implemented version of “use a domain model to guide extraction, then check the extracted entities against that model.”

**Its boundary:** A valid ontology identifier can still be the wrong identifier for a passage. Likewise, validating a product or vendor identifier does not establish that a particular renewal condition applies to that product. Sunstone would need its own contract concepts, registries, and applicability checks.

### Instructor: a particularly useful example of evidence verification

**[Product Fact Extraction with Provenance](https://python.useinstructor.com/examples/product_fact_provenance/)**

This is the most directly reusable small example I found for the verification part.

Each extracted fact carries a **source identifier and an exact quotation**. Python then checks that:

1. The source identifier exists.
2. The quotation appears in that source.
3. The extracted value appears in the quotation after limited normalization.

The application computes the verification result. It does not ask the model to declare its own answer verified. Unsupported facts remain available for review. [Instructor](https://python.useinstructor.com/examples/product_fact_provenance/?utm_source=chatgpt.com)

That is a useful pattern to borrow for Sunstone. For example, an extracted renewal notice period should carry the passage from which it was obtained.

There is still a semantic gap: a quotation containing “5%” might describe a **maximum permitted increase**, a fixed increase, or an exception. Matching the text does not establish which interpretation is correct. The example’s documentation acknowledges limitations around conflicting sources and verification of meaning. [Instructor](https://python.useinstructor.com/examples/product_fact_provenance/?utm_source=chatgpt.com)

**For your implementation, I would reproduce this evidence-checking pattern alongside LangChain, keeping one extraction layer.** You do not need to adopt Instructor simply to use the architectural idea.

### OpenEvals and LangSmith: the evaluation mechanism you are asking about

**[OpenEvals: extraction and tool-call evaluation](https://github.com/langchain-ai/openevals#extraction-and-tool-calls)**  
**[LangSmith: defining code evaluators](https://docs.langchain.com/langsmith/code-evaluator-sdk)**

OpenEvals is a LangChain-maintained evaluator package. Its structured-extraction section includes the Python function **`create_json_match_evaluator`**, which can compare extracted outputs with reference outputs using exact matching. It supports per-key or aggregated results and also has a separate LLM-judge mode. [raw.githubusercontent.com](https://raw.githubusercontent.com/langchain-ai/openevals/main/README.md?utm_source=chatgpt.com)

For Sunstone, exact or explicitly normalized comparisons are appropriate for fields such as:

- Currency and monetary amount.
- Purchased quantity and billing unit.
- Start and end dates.
- Automatic-renewal status.
- Notice period.
- The identity of the governing document.

LangSmith supplies the experiment framework. Its code evaluators receive application outputs and reference answers and return metrics; OpenEvals documents integration with LangSmith for tracking experiments. [Docs by LangChain](https://docs.langchain.com/langsmith/code-evaluator-sdk?utm_source=chatgpt.com)

**This is the missing complement to extraction:** a repeatable way to determine whether changing a prompt, model, schema, or retrieval strategy improves accuracy.

It does require reference answers you trust. LangSmith does not automatically know the correct commercial interpretation of a contract.

### Google’s LangExtract: extraction with source locations

**[LangExtract repository](https://github.com/google/langextract)**  
**[Explicit output-schema example](https://github.com/google/langextract/blob/main/docs/examples/output_schema.md)**

LangExtract is useful when the emphasis is on extracting information while retaining its location in the source text.

It supports extraction classes and attributes, source character intervals, and review visualizations. Current documentation also supports an explicit JSON output schema for compatible Gemini and OpenAI models. Its documented Ollama integration currently does not support user-provided output schemas. [GitHub](https://github.com/google/langextract?utm_source=chatgpt.com)

One consequential detail: unmatched extracted text can be returned with **`char_interval = None`**. The application needs to handle that result explicitly rather than assume every returned item is grounded. [GitHub](https://github.com/google/langextract?utm_source=chatgpt.com)

**Fit for Sunstone:** It is worth evaluating as an extraction component if highlighting the original contractual passage becomes a central feature.

**Its boundary:** A source location establishes where text was found. It does not establish that a normalized amount is correct, that a condition was interpreted correctly, or that an amendment has not superseded the passage. It also does not provide a complete formal ontology reasoner.

### KnowledgeGraphBuilder: a fuller OWL-based reference implementation

**[KnowledgeGraphBuilder repository](https://github.com/DataScienceLabFHSWF/KnowledgeGraphBuilder)**

This is the closest broader implementation I found to:

> Supply an ontology and documents, extract entities and relationships, retain provenance, validate the resulting knowledge graph.

The project takes an **OWL ontology**, generates ontology-guided extraction prompts, aligns evidence to source passages, and validates the assembled graph using **SHACL** constraints and **pySHACL**. [GitHub](https://github.com/DataScienceLabFHSWF/KnowledgeGraphBuilder?utm_source=chatgpt.com)

I would treat it as a **research application and reference architecture**. Its authors explicitly state that their published development benchmarks are not held-out or independently reviewed accuracy measurements. Some evidence-judging capabilities are separate benchmark paths and are not enabled in the public extraction route. [GitHub](https://github.com/DataScienceLabFHSWF/KnowledgeGraphBuilder?utm_source=chatgpt.com)

It is useful to study if you want a formal knowledge graph. It introduces more infrastructure than I would choose for Sunstone’s first contract-extraction feature.

## 2. What “verify the data” should mean in this system

I would make the following checks distinct in the design and in the dashboard. This is my proposed division for Sunstone:

| Check | What it establishes | What can still be wrong |
|---|---|---|
| **Structural validation** | Required fields, data types, and permitted values are satisfied. | A perfectly valid number can have been copied from the wrong table. |
| **Ontology or vocabulary validation** | An entity, relationship, or identifier is permitted by the domain model. | The permitted entity can still be the wrong entity for the passage. |
| **Evidence matching** | The cited source and quotation exist. | The quotation might not support the interpretation. |
| **Applicability checking** | The fact has been assessed against the relevant product, period, conditions, and document precedence. | An automated assessment can miss an exception or an unavailable amendment. |
| **Reference-based evaluation** | The application’s output agrees with reviewed answers on the evaluation set. | Performance can differ on unfamiliar document families. |

Consider a fictional contract that states:

> Annual subscription fee: $12,000, covering 100 users.

An extractor might return `unit_price = 12000` and `quantity = 100`. Both values have valid types, both numbers appear in the document, and both properties might be permitted by the ontology.

The result is still wrong if the system interprets $12,000 as the annual price **per user**.

This is why I would preserve the **amount, unit, price basis, applicable period, and supporting evidence together**. Those relationships carry much of the financial meaning.

A second LLM can help assess interpretation, but its agreement is another assessment—not independent ground truth.

## 3. The architecture I would use for Sunstone

My recommendation is:

**LinkML domain model → LangChain structured extraction → deterministic checks and applicability review → accepted facts → LangSmith evaluation of the complete workflow.**

Here is the processing path for an individual contract packet:

```mermaid
flowchart TD
    O["Versioned domain model"] --> E["Extract candidate facts"]
    D["Contract packet with source locations"] --> E
    E --> C["Check structure, evidence and applicability"]
    O --> C
    D --> C
    C --> G{"Acceptance rules satisfied?"}
    G -->|Yes| A["Accepted facts for Sunstone"]
    G -->|No| R["Review, bounded retry or abstention"]
```

**LangSmith evaluation sits around this workflow:** it runs reviewed test packets through the same processing path and compares the results with expected answers. For a new production document, those expected answers usually do not exist yet, so acceptance depends on the configured checks and review policy.

### A. Define the domain meaning in one place

I would start with a small model containing concepts such as:

| Concept | Meaning the model should preserve |
|---|---|
| `Agreement` | Which parties and services the agreement covers. |
| `OrderLine` | The purchased product, quantity, entitlement, and period. |
| `PriceTerm` | Amount, currency, billing unit, billing frequency, and conditions. |
| `RenewalRule` | How renewal happens and which conditions apply. |
| `NoticeRequirement` | Who must notify whom, how much notice is required, and the event from which it is measured. |
| `Amendment` | Which document or provision changes, and when the change applies. |
| `EvidenceSpan` | The document version, page or passage, and quoted support for a claim. |

This is where an ontology adds value: it gives terms precise meanings and connects them. For example, a notice requirement **applies to** a renewal rule; an amendment **changes** a price term; an evidence span **supports** a claim.

### B. Use LinkML as the bridge to Python

**[LinkML’s Pydantic generator](https://linkml.io/linkml/generators/pydantic.html)** can generate Pydantic classes from a LinkML model. LangChain’s structured-output interface can use Pydantic models to describe and validate the response structure. That gives you a practical connection between the domain model and the extraction call. [linkml documentation](https://linkml.io/linkml/generators/pydantic.html?utm_source=chatgpt.com)

There is a material qualification: **generated Pydantic models do not necessarily enforce every constraint expressible in LinkML.** LinkML’s own documentation describes its Pydantic validation plugin as less complete than its JSON Schema plugin. I would therefore treat generated classes as the extraction interface and separately enforce the canonical model’s constraints and business rules. [linkml documentation](https://linkml.io/linkml/code/validator.html?utm_source=chatgpt.com)

If “ontology” means a controlled business vocabulary with typed relationships, this is a reasonable starting point. If you need formal RDF/OWL interoperability and graph constraints, **[pySHACL](https://github.com/RDFLib/pySHACL)** provides RDF conformance checking—but that remains a check against specified constraints, not proof of what a contract says. [GitHub](https://github.com/RDFLib/pySHACL?utm_source=chatgpt.com)

### C. Extract candidate facts with evidence

Each candidate should retain enough information to inspect it later:

- The concept and entity it describes.
- The original wording and normalized value.
- Currency, unit, period, and conditions where relevant.
- Source document and version.
- Page or passage location.
- Supporting quotation.
- Any ambiguity or competing value.

I would keep these outcomes distinguishable:

- A supported value.
- Information not found in the supplied documents.
- Conflicting values.
- Information that is not applicable.
- A document or passage that could not be processed reliably.

In particular, **“no renewal provision found” must not silently become “automatic renewal is false.”**

### D. Check before promoting facts into reporting

For Sunstone, I would implement inexpensive deterministic checks first: source existence, quotation matching, allowed currencies and units, date relationships, and applicable arithmetic.

Then handle interpretation and document relationships. For example:

- Does this amount apply to the whole bundle or one unit?
- Is the rate fixed, capped, or conditional?
- Does the order form override the general agreement?
- Is the amendment effective during the period being analyzed?
- Is a quantity an entitlement, a commitment, an observed usage amount, or a billing quantity?

Unresolved cases should remain reviewable. A bounded second extraction or verifier call can help, but should use the same spending controls as the initial call.

## 4. How I would evaluate it

I would use **OpenEvals for straightforward structured comparisons** and **LangSmith code evaluators for Sunstone-specific rules**. Both are documented mechanisms; the contract-specific evaluation logic would be our implementation. [raw.githubusercontent.com](https://raw.githubusercontent.com/langchain-ai/openevals/main/README.md?utm_source=chatgpt.com)

The evaluation dataset would contain:

1. A complete contract packet or intentionally incomplete packet.
2. Reviewed expected facts.
3. Supporting passages.
4. The governing document for each disputed field.
5. Expected unknowns, conflicts, and review decisions.

The reference answers should be reviewed independently of the extractor being tested. Related orders, amendments, and near-duplicate templates should stay together when separating development examples from held-out evaluation examples.

### The metrics I would prioritize

| Metric | What it tells Sunstone |
|---|---|
| **Critical-field accuracy** | Whether amounts, currencies, quantities, dates, and renewal conditions are correct. |
| **Fact precision and recall** | Whether the system invents facts or misses relevant ones. |
| **Evidence support** | Whether cited passages support the claims, beyond merely containing matching text. |
| **Correct governing-document selection** | Whether the system applies the right order, amendment, or agreement. |
| **Appropriate abstention** | Whether it avoids asserting a value when the documents are insufficient. |
| **Accuracy among automatically accepted results** | How reliable the results are that proceed without review. |
| **Automatic acceptance coverage** | How much work is actually being automated. |
| **Review effort and processing cost** | Whether the workflow improves the economics of the existing process. |

**Accuracy and coverage need to be considered together.** A system that declines every difficult document may produce few wrong accepted facts while still delivering little operational value.

For your CSU–OpenAI sample, a useful test would require the application to recognize the order form’s explicit **no automatic renewal** provision and retain its negotiated renewal condition. The relevant language is on page 31. [calmatters.org](https://calmatters.org/wp-content/uploads/2026/02/CSU-OpenAI-Services-Agreement-.pdf?utm_source=chatgpt.com)

Another test would provide only the historical agreement and ask about current terms. Because CSU says it subsequently renewed the arrangement, the appropriate result would identify that the supplied historical packet is insufficient to establish the complete current agreement. [www.calstate.edu](https://www.calstate.edu/impact-of-the-csu/technology/ai-empowered-csu/Pages/ai-faq.aspx?utm_source=chatgpt.com)

Those tests exercise interpretation and evidence discipline, not just JSON formatting.

## 5. Two published architectures worth reading

### ODKE+: ontology-guided extraction followed by grounding and corroboration

**[ODKE+: Ontology-Guided Open-Domain Knowledge Extraction with LLMs](https://arxiv.org/abs/2509.04696)**

This paper describes a pipeline with evidence retrieval, ontology-guided extraction, a second-LLM grounding step, and a corroboration component that ranks and normalizes candidate facts before ingestion.

It is a direct architectural precedent for what you are proposing. Its application is open-domain knowledge extraction; I would use its separation of responsibilities as a reference, rather than assume its reported performance transfers to contracts. [arxiv.org](https://arxiv.org/abs/2509.04696?utm_source=chatgpt.com)

### AWS: keep candidate extractions separate from accepted knowledge

**[AWS Prescriptive Guidance: Information Extraction in the Data Layer](https://docs.aws.amazon.com/prescriptive-guidance/latest/semantic-layer-agentic-ai-ontology-reasoning-virtual-knowledge-graph/data-layer.html)**

AWS describes ontology-guided entity and relationship extraction, normalization, SHACL checks, and provenance tracking. Its design retains comprehensive candidate extractions separately from the curated knowledge that passes acceptance checks. [AWS Prescriptive Guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/semantic-layer-agentic-ai-ontology-reasoning-virtual-knowledge-graph/data-layer.html?utm_source=chatgpt.com)

That separation is particularly useful for Sunstone: you can preserve what the extractor proposed, show why a value was accepted or flagged, and keep unresolved claims out of financial calculations.

## My recommendation for your project

I would build the first version around **LinkML, LangChain, ordinary Python validators, OpenEvals, and LangSmith**:

- **LinkML** defines the commercial concepts and relationships.
- **LangChain** extracts candidate facts into generated or deliberately mapped schemas.
- **Python checks** validate evidence and enforce financial and document rules.
- **OpenEvals and LangSmith** measure accuracy, omissions, abstention, review burden, latency, and estimated inference cost.

Use **OntoGPT as the strongest ontology-native reference**, and borrow the **Instructor provenance example** for the evidence-checking implementation. Evaluate LangExtract if source highlighting and extraction alignment become major requirements.

This also gives you a disciplined way to compare the local models you are using with hosted models: the same contract packets, the same reviewed answers, and the same acceptance criteria.

For Sunstone, the resulting feature would be concrete: **import a contract packet, produce commercial facts with inspectable evidence, show which checks passed, and measure the accuracy and full cost of producing usable results.** Realized savings would remain a later, separately evidenced outcome; the extraction evaluation would establish whether the information feeding those decisions is reliable enough to use.