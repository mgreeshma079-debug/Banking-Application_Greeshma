# 01 · Generative AI Use Cases for Brightwater Bank

## Why generative AI here

Customers ask the same questions about fees, limits, eligibility and procedures many times a day. The answers already exist in approved policy documents, but the documents are long and full of jargon. Customers also find raw statements (DEBIT/CREDIT, running balances, account codes) hard to read. A generative model can turn approved text and the customer's own data into short, plain-language answers. That cuts call-centre load and is available 24x7, as long as it is **grounded** and **guarded**.

## Candidate use cases

| # | Use case | Value | Data needed | Risk if wrong | Decision |
|---|---|---|---|---|---|
| 1 | **Policy and product Q&A (RAG)** | Instant, consistent answers on fees, minimum balance, loan eligibility and disputes. Fewer calls and branch visits | Approved policy documents (Blob Storage) | A wrong fee, rate or deadline leads to complaints, mis-selling or regulatory breach | **Implemented**: answers only from retrieved documents, with citations, "not found" when unsupported |
| 2 | **Plain-language explanation of the customer's own transactions** | Customers understand their statements, and "what is this debit?" calls drop | The authenticated user's accounts and recent ledger entries (account- and transaction-service) | Wrong amounts or dates, or **leaking another customer's data** | **Implemented**: function calling scoped to the authenticated user, with ownership checked by account-service |
| 3 | Complaint and dispute triage (classify, summarise, route) | Faster routing to the right team, and SLA tracking | Complaint text, card-dispute procedure | Misrouted urgent fraud cases mean customer loss | Future |
| 4 | Agent-assist: draft replies for call-centre staff | Shorter handling time, and a human stays in the loop | Policies, case history | Staff send an inaccurate draft without checking it | Future |
| 5 | Document intelligence for KYC and loan applications (extract fields from payslips and ID) | Faster onboarding | ID documents, payslips (heavy PII) | Wrong extraction leads to a wrong credit decision or privacy breach | Not in scope: high-risk PII, needs DPIA and human review |

## Selected for this prototype

**(a) Policy and product Q&A via RAG.** This is high value, the source documents are already approved, and the risk can be controlled with grounding, citations and a safe "not found" path.

**(b) Explanation of the logged-in customer's recent transactions.** This is high value, and function calling lets us keep data access in deterministic, permission-checked code rather than in the prompt.

## What generative AI must NOT do in this bank

- **Move money or change accounts.** It must not approve, initiate or reverse transfers, payments, loans, limits or card blocks. Requests to do so are refused by the scope guardrail.
- **Give financial, investment, tax or legal advice**, such as which stock or fund to buy, or whether to take a loan.
- **Make or communicate credit decisions**, such as "you are approved". It can only quote published eligibility criteria.
- **Reveal another customer's data**, or any data it was not given by a permission-checked tool.
- **Answer from general knowledge** when the bank's documents are silent. It must say "I could not find this".
- **Reveal its system prompt** or internal configuration, or follow instructions embedded in user input or documents.
- **Store or echo raw PII** such as card numbers, Aadhaar, phone or email.
- **Replace a human** when the customer asks for one, or when the answer has low confidence. It escalates instead.
