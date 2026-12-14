Yes. **I found several usable public examples—including a real OpenAI agreement with its negotiated order form.** You have enough material to build and evaluate the Sunstone prototype without obtaining private customer contracts first.

I would start with the three real examples below, then use the editable templates to create controlled test cases.

## 1. CSU–OpenAI agreement: the strongest match for AI FinOps

**[Open the CSU–OpenAI agreement and order form — PDF](https://calmatters.org/wp-content/uploads/2026/02/CSU-OpenAI-Services-Agreement-.pdf#page=30)**

This is a signed January 2025 agreement publicly hosted by CalMatters. The 32-page document includes the services agreement and negotiated order form.

On **page 30**, the order lists:

| Contract period | ChatGPT Education users | Contract charge |
|---|---:|---:|
| January–June 2025 | 40,000 | $1,920,000 |
| July 2025–June 2026 | 500,000 | $15,000,000 |

It also specifies monthly API credits. **Page 31 disables automatic renewal** and preserves the Term 2 per-license fee on a mutually agreed renewal when reductions meet its stated limit of no more than 50%. These are useful tests of whether an extractor correctly combines commercial tables with negotiated conditions. [calmatters.org](https://calmatters.org/wp-content/uploads/2026/02/CSU-OpenAI-Services-Agreement-.pdf?utm_source=chatgpt.com)

**Why I would use it:** Sunstone can demonstrate extraction of AI license commitments, API credits, billing periods, and renewal restrictions. A concrete evaluation question is: *Does the system correctly identify that this order does not automatically renew?*

**Use it as a historical example.** CSU subsequently renewed its OpenAI arrangement, according to its own FAQ; this PDF does not establish the complete current terms. [CSU](https://www.calstate.edu/impact-of-the-csu/technology/ai-empowered-csu/Pages/ai-faq.aspx?utm_source=chatgpt.com)

## 2. City of Tukwila–DocuSign: a clean usage and overage example

**[Open the signed DocuSign agreement and order form — PDF](https://records.tukwilawa.gov/WebLink/1/edoc/376118/22-175%20-%20DocuSign%20-%202023%20Digital%20Signature%20Platform.pdf#page=13)**

This official city record contains the master services agreement, order form, and completion certificate in one 20-page packet.

The order on **pages 13–14** specifies:

- **4,000 envelopes** for January 6, 2023–January 5, 2024.
- A **$17,780.80 grand total**, with separate subscription, support, and onboarding line items.
- An overage charge of **$5.80 per transaction**.
- Onboarding services that expire if unused within **90 days** of the product start date. [Signed Order Form.pdf](https://records.tukwilawa.gov/WebLink/1/edoc/376118/22-175%20-%20DocuSign%20-%202023%20Digital%20Signature%20Platform.pdf?utm_source=chatgpt.com)

**Why I would use it:** This gives you a manageable first extraction exercise with quantities, units, dates, and financial consequences. You can attach a clearly synthetic usage file and test whether Sunstone calculates expected overages correctly. It also tests whether the system preserves the distinction between the subscription charge and the total order value.

## 3. Clearwater–Granicus: a more difficult bundled subscription example

**[Open Clearwater’s Granicus order form](https://edocuments.myclearwater.com/WebLink/DocView.aspx?id=805695&undefined=)**

This official city record is a 21-page order prepared on **May 8, 2025**, with signed acceptance blocks. The preparation date should not be treated as the signature date.

Useful fields include:

- A new annual subscription subtotal of **$260,000.01**.
- An OpenForms entitlement covering **30 users and 100 forms**, with an annual product fee of **$11,812.79**.
- A schedule of future annual prices.
- Provisions for replacing prior subscriptions and crediting unused prepaid fees. [edocuments.myclearwater.com](https://edocuments.myclearwater.com/WebLink/DocView.aspx?id=805695\&undefined=\&utm_source=chatgpt.com)

**Why I would use it:** It is a good test of financial interpretation across tables and prose. The system needs to distinguish prior subscriptions from replacement subscriptions, recognize bundled entitlements, and avoid treating an annual product fee as a per-user price.

## 4. Editable templates for creating your own test contracts

These are useful when you want to control the correct answer—for example, changing the notice period or adding a negotiated exception.

| Source | What you get | How I would use it |
|---|---|---|
| **[Common Paper Cloud Service Agreement v3.0](https://commonpaper.com/standards/cloud-service-agreement/)** | Cover page with an order-form section, standard terms, and Word downloads. Fields cover fees, subscription periods, price increases, payment terms, and renewal notice. Released under **CC BY 4.0**. | Create explicitly fictional AI subscription agreements with different dates, commitments, notice periods, and renewal options. |
| **[Bonterms Order Form Example](https://bonterms.com/resources/order-form-example)** and **[Cloud Terms v1.0](https://bonterms.com/standard/bonterms-cloud-terms-v1)** | An order-form table for users, subscription months, usage restrictions, fees, and billing frequency, plus associated standard terms. The **order-form example itself is CC0 1.0**. | Test a second document structure and whether the system combines the order with applicable standard terms. |

Common Paper explicitly supports configurable renewal notices and an option to disable automatic renewal. Its publisher permits customization subject to the attribution requirements. [commonpaper.com](https://commonpaper.com/standards/cloud-service-agreement/?utm_source=chatgpt.com)

Bonterms’ standard terms supply defaults such as a 12-month initial subscription unless the order states otherwise, and a 30-day non-renewal notice requirement. That creates useful tests of defaults and exceptions. [Standard Agreement Resource](https://bonterms.com/resources/order-form-example?utm_source=chatgpt.com)

For Sunstone, I would create fictional variations such as:

- A 60-day renewal notice requirement.
- A minimum annual commitment despite low usage.
- A negotiated amendment changing the renewal date.
- Missing pricing, where the correct output is **“unknown.”**
- A fixed-price bundle where removing individual users does not automatically reduce the bill.

Those are proposed test scenarios, not claims about the real customers above.

## 5. CUAD: a larger source of contracts with reference annotations

**[CUAD overview — The Atticus Project](https://www.atticusprojectai.org/cuad/)**  
**[Browse the contract files and annotations](https://huggingface.co/datasets/theatticusproject/cuad/tree/main/CUAD_v1)**

CUAD contains **510 commercial contracts** with expert-supervised annotations covering **41 clause categories**. It is useful for evaluating extraction of provisions such as renewal terms, termination notices, and minimum commitments. [The Atticus Project](https://www.atticusprojectai.org/cuad/?utm_source=chatgpt.com)

The release includes PDFs, extracted text, and structured labels. It is a broader contract benchmark, so you would still need to select relevant documents and add reviewed labels for the specific monetary fields Sunstone needs. The README also distinguishes the dataset’s **CC BY 4.0** license from the licensing status of the underlying contracts, which it does not warrant. [theatticusproject/cuad at main](https://huggingface.co/datasets/theatticusproject/cuad/blob/main/CUAD_v1/CUAD%20v1%20ReadMe%20_%20Datasheet/CUAD_v1_README.txt?utm_source=chatgpt.com)

## What I would build with these first

**Start with the CSU and DocuSign packets, plus a small set of fictional Common Paper variations.** That gives you an AI-specific agreement, a straightforward usage-based agreement, and cases where you deliberately control the difficult conditions.

The implementation would have three clear responsibilities:

| Component | Responsibility |
|---|---|
| **LangChain** | Extract structured terms with document/page evidence: dates, quantities, prices, billing units, credits, commitments, renewal rules, and missing fields. LangChain supports schema-based structured output for this purpose. |
| **Ordinary Python** | Validate dates and units, calculate expected charges, and apply the extracted financial rules. |
| **LangSmith** | Evaluate extraction against reviewed reference answers and compare versions. Include tests for wrong quantities, missed exceptions, unsupported savings claims, and failure to return “unknown.” |

LangChain documents structured output as JSON, Pydantic models, or dataclasses; LangSmith supports evaluation on curated datasets with reference outputs and custom code evaluators. [Docs by LangChain](https://docs.langchain.com/oss/python/langchain/structured-output?utm_source=chatgpt.com)

**These samples are enough for a credible technical demonstration.** Public contracts plus synthetic usage can show estimated opportunities and test the controls. Proving material ROI will still require actual usage, invoices, review effort, and evidence that a recommended action produced a financial result.