**Yes—the FinOps Foundation already publishes a substantial part of the data model you need through FOCUS’s Contract Commitment dataset.** It provides a much stronger starting point than creating the financial vocabulary yourself.

For the complete scope you described—AI and cloud contracts, pricing, licensing terms, policies, and use agreements—I found several complementary standards. **My recommendation is to use FOCUS for the financial model, selected FIBO concepts for contracts, and ODRL/TOSL for usage policies, with a small Sunstone extension for renewal mechanics and evidence.**

I did not find a single FinOps Foundation RDF/OWL ontology that covers that entire scope. What the Foundation publishes is a normative data specification with defined datasets, fields, relationships, controlled values, and validation requirements. That can still serve as the foundation for your extraction schema.

## 1. Start with FOCUS’s Contract Commitment dataset

**[FOCUS Contract Commitment dataset](https://focus.finops.org/docs/specification/v1-5/datasets/contract-commitment/)**  
**[FOCUS data model](https://focus.finops.org/docs/specification/v1-5/datasets/data-model/)**

This is the most directly relevant finding.

FOCUS now includes separate datasets for **Cost and Usage, Contract Commitment, Invoice Detail, and Billing Period**, plus a **SKU Price dataset in preview**. The Contract Commitment dataset describes contractual terms between a provider and customer. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/datasets/data-model/?utm_source=chatgpt.com)

**Version note:** As of December 8, 2026, the official repository identifies **FOCUS 1.5**, released December 3, as the latest release. The links here use that version. [GitHub](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/releases/tag/v1.5?utm_source=chatgpt.com)

### It already defines many of your extraction targets

| Information to extract | Existing FOCUS fields |
|---|---|
| Agreement identifier | `ContractId` |
| Agreement dates | `ContractPeriodStart`, `ContractPeriodEnd` |
| Individual commitment | `ContractCommitmentId`, `ContractCommitmentDescription`, `ContractCommitmentType` |
| Commitment dates | `ContractCommitmentPeriodStart`, `ContractCommitmentPeriodEnd` |
| Monetary commitment | `ContractCommitmentCost`, `BillingCurrency` |
| Committed quantity and unit | `ContractCommitmentQuantity`, `ContractCommitmentUnit` |
| Spend versus usage commitment | `ContractCommitmentCategory` |
| Payment structure | `ContractCommitmentPaymentModel`, `ContractCommitmentPaymentInterval`, `ContractCommitmentPaymentUpfrontPercentage` |
| Applicability | `ContractCommitmentApplicability` |
| Status and updates | `ContractCommitmentLifecycleStatus`, `ContractCommitmentCreated`, `ContractCommitmentLastUpdated` |

These are existing standardized fields, not proposed Sunstone names. The model distinguishes the overall contract from individual commitments within it, including their different periods. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/datasets/contract-commitment/?utm_source=chatgpt.com)

That distinction matters. A multiyear agreement might contain an annual spending commitment, a shorter promotional credit period, and product-specific obligations. A single “contract amount” field would lose those relationships.

### Applicability is more structured than a list of covered services

`ContractCommitmentApplicability` can represent inclusions, exclusions, and the fraction of cost or usage that counts toward a commitment. It also has **`IsComplexScope`** for applicability logic that exceeds the schema’s capabilities. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/columns/contract-commitment/contract-commitment-applicability/?utm_source=chatgpt.com)

That is useful for extracting a provision such as:

> This commitment applies to specified services, excluding purchases through a particular marketplace.

For Sunstone, the practical consequence is that complex exceptions can remain explicitly unresolved while retaining the original clause.

### Preserve the meanings of the financial fields

`ContractCommitmentCost` means the monetary value of the commitment. It should not be treated as a generic total contract value or an actual invoice charge. FOCUS explicitly distinguishes spend commitments from usage commitments and specifies different nullability requirements. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/columns/contract-commitment/contract-commitment-cost/?utm_source=chatgpt.com)

Similarly, a committed quantity is not a complete description of license rights. “We commit to purchasing 500 seats” and “these categories of people may use the software” are related facts, but they require different representations.

### Negotiated rate cards have a model too

The **[SKU Price dataset](https://focus.finops.org/docs/specification/v1-5/datasets/sku-price/)** provides a structure for offered unit prices, effective periods, currency, quantity tiers, and contract association. It is currently a **preview**, with its inclusion requirement excluded from conformance while in that state. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/datasets/sku-price/?utm_source=chatgpt.com)

This gives you a starting point for negotiated AI token rates or cloud service rates. Matching those prices to incurred charges requires the relevant provider, price identifier, contract, effective period, currency, and price type; a SKU identifier alone is insufficient. [FOCUS Specification 1.5](https://focus.finops.org/docs/specification/v1-5/datasets/sku-price/?utm_source=chatgpt.com)

**My judgment:** FOCUS should be Sunstone’s financial foundation. It already supplies much of the terminology and structure you need to connect extracted commercial terms to cost and usage.

## 2. FIBO supplies a genuine contract ontology

**[Financial Industry Business Ontology—FIBO](https://github.com/edmcouncil/fibo)**  
**[FIBO Contracts ontology file](https://github.com/edmcouncil/fibo/blob/master/FND/Agreements/Contracts.rdf)**

FIBO is a formal ontology. Its Foundations domain includes general concepts that can be reused outside financial instruments. [GitHub](https://github.com/edmcouncil/fibo?utm_source=chatgpt.com)

I inspected its actual Contracts ontology. Relevant concepts include:

- `Contract`
- `ContractDocument`
- `ContractParty`
- `MasterAgreement`
- `ContractualCommitment`
- `NotificationProvision`
- `ExtensionProvision`
- `TerminationProvision`
- `EarlyTerminationProvision`

The distinction between **a contract and a document recording its terms** is especially useful for your application. One commercial arrangement can be represented across a master agreement, order form, amendment, and incorporated policy.

FIBO also supplies relationships and properties for parties, effective dates, contractual elements, and contract hierarchy. Those provide semantic foundations for Sunstone’s records.

**What you would still add:** operational detail such as the notice offset, calendar versus business days, delivery requirements, triggering event, and which particular subscription a condition governs.

There is also a precision issue worth preserving: FIBO’s `supersedes` relationship describes one contract replacing another. A clause-level amendment needs a more specific relationship; it should not automatically be interpreted as replacing the whole agreement.

**My recommendation:** Reuse a selected portion of FIBO’s contract vocabulary and map Sunstone’s practical fields to it.

## 3. ODRL and TOSL cover policies and use agreements

These are the best matches I found for the **permissions, restrictions, and obligations** in AI and cloud use agreements.

### ODRL: the general policy model

**[W3C ODRL Information Model](https://www.w3.org/TR/odrl-model/)**

ODRL represents policies governing the use of content and services. Its concepts include:

- **Permission:** an action a party may perform.
- **Prohibition:** an action a party may not perform.
- **Duty:** an obligation associated with a policy or permission.
- **Party:** the relevant provider, customer, or other actor.
- **Asset:** the service, data, or other subject of the rule.
- **Constraint:** a condition limiting the rule’s applicability.

It is a W3C Recommendation, with a formal information model and vocabulary. [w3.org](https://www.w3.org/TR/odrl-model/?utm_source=chatgpt.com)

For Sunstone, I would use that structure to represent rules such as:

- Which entities may use a purchased service.
- Which uses of customer data are permitted.
- Which activities are prohibited.
- Which obligations apply when access ends.
- Which conditions require approval or notification.

Those are proposed applications of the model. **AI-specific concepts such as provider training on customer prompts need explicit definitions or a suitable profile.** The core ODRL model should not be assumed to supply every AI contract term.

It also represents a policy; it does not itself enforce that policy against a provider.

### TOSL: a SaaS-specific ontology built on ODRL

**[Terms of Service Language ontology](https://isa-group.github.io/tosl/)**  
**[TOSL repository, ontology, and examples](https://github.com/isa-group/tosl)**

TOSL is unusually close to your description. It is designed to represent contractual terms in **SaaS Terms of Service** using ODRL.

Its documented coverage includes:

- Contract modification and termination.
- Prior notice and justification.
- Content removal.
- Liability and limitations.
- Governing law and dispute resolution.
- Obligations, permissions, and prohibitions.

The repository includes a Turtle ontology file, representations of real agreements, and SPARQL queries. [isa-group.github.io](https://isa-group.github.io/tosl/?utm_source=chatgpt.com)

Its emphasis is analyzing SaaS contractual responsibilities and potentially unfair terms. It is not a financial commitment or pricing schema.

**My recommendation:** Use ODRL as the general policy foundation and examine TOSL for the SaaS-specific concepts you need. Combine those with the FOCUS financial records through explicit relationships.

## 4. Common Paper provides a practical SaaS field inventory

**[Common Paper Cloud Service Agreement](https://commonpaper.com/standards/cloud-service-agreement/)**  
**[Common Paper API schemas](https://api.commonpaper.com/docs/api/~schemas)**

Since we already identified Common Paper as a source of sample agreements, it is also useful as a check on the fields your extractor should understand.

Its API documentation includes structured SaaS order-form fields such as:

- `max_users`
- `max_consumption`
- `consumption_units`
- `subscription_period`
- `subscription_start_date`
- `subscription_auto_renew`
- `subscription_renewal_notice_days`
- `fee_amount`
- `fee_period`
- `fee_custom_unit`
- `fees_currency`

These are fields in Common Paper’s application model, rather than a vendor-neutral ontology. Their semantics also need inspection: for example, `subscription_auto_renew` is an application-specific enum, not a straightforward Boolean. [api.commonpaper.com](https://api.commonpaper.com/docs/api/~schemas?utm_source=chatgpt.com)

**My recommendation:** Use its contract and schema as a completeness checklist for subscription and renewal terms. Define Sunstone’s normalized meanings explicitly rather than copying application-specific defaults.

The Foundation itself supports the need for these additional fields: its SaaS guidance calls for tracking **renewal dates, termination notice periods, auto-renewal clauses, price locks, true-up requirements, and entitlements**. Those requirements go beyond the core commitment fields. [FinOps Framework Technology Category](https://www.finops.org/framework/technology-categories/saas/?utm_source=chatgpt.com)

## 5. Evidence has an existing ontology too: PROV-O

**[W3C PROV-O](https://www.w3.org/TR/prov-o/)**

PROV-O is a standard ontology for describing provenance: the entities, activities, and agents involved in producing information, and the relationships among them. It supports domain-specific extensions. [w3.org](https://www.w3.org/TR/prov-o/?utm_source=chatgpt.com)

For your extraction workflow, I would map:

- The source document to an **entity**.
- The extraction run to an **activity**.
- The extraction system or reviewer to an **agent**.
- The extracted assertion to another **entity** derived from the source.

Sunstone would add the details needed for inspection and evaluation: page, passage, exact quotation, document version, model version, and review result.

That lets you answer two separate questions:

> What commercial term does Sunstone currently accept?

> Which document and processing steps produced that accepted term?

The second question is essential when an extraction is challenged or an agreement changes.

## 6. What I would actually assemble for Sunstone

I would create a **versioned Sunstone contract profile**: a focused application model with explicit mappings to these existing standards.

A “profile” here means choosing the concepts you need, defining how you use them, and adding the fields that are specific to your workflow. It does not require deploying every ontology in full.

| Part of the Sunstone model | Existing foundation | Sunstone-specific detail |
|---|---|---|
| Provider, contract, commitment identifiers | FOCUS; FIBO for parties and agreements | Mapping document references to provider billing identifiers |
| Commitment amount, quantity, period, payment structure | FOCUS Contract Commitment | Extraction evidence and unresolved conditions |
| Unit prices and rate validity | FOCUS SKU Price preview | Version management and any unsupported rating logic |
| Master agreements, orders, and contract documents | FIBO | Document classification and clause-level amendment relationships |
| Renewal and cancellation conditions | FIBO concepts; Foundation SaaS guidance; Common Paper field inventory | Trigger, notice offset, calendar basis, delivery method, exceptions |
| Permissions, restrictions, and duties | ODRL; selected TOSL concepts | AI-specific actions, data categories, service scope, and exceptions |
| Provenance and review | PROV-O | Page and passage locations, extraction status, reviewer decisions |
| Internal spending and approval policy | Sunstone application model, linked to policy concepts | Budget owner, threshold, approval route, and business scope |

**This table is my proposed design, not a claim that all those fields are already provided by one standard.**

### A concrete example

Suppose a **fictional** AI vendor contract says:

- The customer commits to $120,000 of eligible annual usage.
- Only specified services count toward the commitment.
- Renewal requires a new written agreement.
- Customer data may not be used to train the provider’s models.

I would represent that as several connected records:

| Extracted meaning | Where it belongs |
|---|---|
| $120,000 annual spend commitment | FOCUS-aligned commitment record |
| Which services count | FOCUS applicability structure, or an explicit unresolved condition if too complex |
| Renewal requires written agreement | A structured renewal provision associated with the agreement |
| Training restriction | An ODRL-style prohibition using a clearly defined AI action |
| Source for each assertion | Document and passage evidence linked through the provenance model |

The $120,000 commitment would remain distinct from actual billed charges. The training restriction would remain distinct from the spending commitment. Both would be connected to the same agreement and relevant services.

That separation makes it possible to ask meaningful questions:

- Are we consuming the services that satisfy the commitment?
- What spending remains at risk?
- What changes are contractually available at renewal?
- Would a cheaper service satisfy the same usage-policy requirements?
- Which findings have adequate evidence to support a decision?

### Three implementation details I would make explicit

**First, document identifiers and billing identifiers need a mapping.** A quote number extracted from a PDF should not automatically be assumed to match the contract identifier in a provider’s export.

**Second, vendor obligations and internal policies need different sources of authority.** An internal policy requiring approval for spending does not change the vendor’s contractual minimum commitment. Both belong in Sunstone, with their scope and authority preserved.

**Third, extraction uncertainty belongs in the model.** “Not found in the supplied documents,” “conflicting provisions,” and “not applicable” should remain different states. They should not be converted into zero amounts, false flags, or invented dates merely to satisfy a schema.

## Where I would start

For your immediate work, I would prioritize these resources in this order:

1. **[FOCUS Contract Commitment](https://focus.finops.org/docs/specification/v1-5/datasets/contract-commitment/)** — the financial fields to extract.
2. **[FIBO Contracts](https://github.com/edmcouncil/fibo/blob/master/FND/Agreements/Contracts.rdf)** — the meaning and relationships of contracts, documents, commitments, and provisions.
3. **[ODRL](https://www.w3.org/TR/odrl-model/)** and **[TOSL](https://github.com/isa-group/tosl)** — the use-policy structure.
4. **[Common Paper’s schemas](https://api.commonpaper.com/docs/api/~schemas)** — a practical check for missing SaaS subscription and renewal fields.
5. **[PROV-O](https://www.w3.org/TR/prov-o/)** — the evidence relationships.

The next useful artifact is therefore a **small, explicit extraction model mapped to these standards**, with field definitions, applicability rules, required evidence, and validation tests. That would give LangChain a precise output target and LangSmith a set of independently reviewable expectations, while keeping Sunstone aligned with the financial data model you are already using.