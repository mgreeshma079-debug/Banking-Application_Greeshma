# 02 · LLM Fundamentals: Tokens, Context, Parameters, Cost

Deployments: chat **`gpt-5.1`** (model `gpt-5.1-2025-11-13`) and embeddings **`text-embedding-3-small`** (1,536 dimensions). Both run on Azure OpenAI (Azure AI Foundry), API version `2025-04-01-preview`.

## 1. Concepts, and why grounding matters in a bank

- **Tokens.** A model reads and writes *tokens*: word pieces of about 4 characters of English each. For example, "minimum balance" is 2 tokens and "INR 10,000" is 4. Everything is measured in tokens: the prompt (system prompt, few-shot examples, retrieved context, question), the answer, the limits and the price. We count tokens with `tiktoken` (cl100k) before sending a question, and read the exact counts from the API's `usage` field afterwards.
- **Context window.** This is the maximum number of tokens one request can hold (input plus output). GPT-5.1's window is very large (several hundred thousand tokens; check the model card in Foundry for the exact figure). A bigger window is **not** a reason to send more, because cost and latency grow with every token and accuracy can drop when relevant facts are buried in noise. We therefore set our own budget: at most **3,000 context tokens** of retrieved chunks (`MAX_CONTEXT_TOKENS`). If retrieval returns more, the lowest-ranked chunks are dropped.
- **Hallucination.** The model predicts plausible text; it does not look facts up. If asked about something it was not given, it can produce a confident, fluent and **wrong** answer, such as an invented fee. Experiment E5 measured this directly: **without retrieval, 40 of 63 factual statements (63%) were unsupported** by the bank's documents. With retrieval, it was **2 of 28 (7%)**.
- **Grounding.** We give the model the relevant passages from the bank's approved documents and instruct it to answer **only** from them, with citations. In a bank, a wrong number about fees, interest or deadlines is a mis-selling or conduct risk, not just a bad answer. That is why the system is designed so that **no source means no answer**: below the similarity threshold the model is not called at all, and an answer without a valid citation is withheld.
- **Reasoning effort (GPT-5.x specific).** GPT-5.1 can "think" with hidden reasoning tokens before answering. We set `reasoning_effort=none`. It lowers latency and cost (no hidden reasoning tokens are billed as output), and it makes the model accept `temperature` and `top_p` again, which we need for low-variance policy answers.

## 2. Token logging (every call)

Every Azure OpenAI call writes one JSON log line read from `response.usage` ([llm.py](../services/ai-assistant-service/app/llm.py)), for example:

```json
{"service":"ai-assistant-service","correlation_id":"…","msg":"llm chat call","purpose":"rag_answer","deployment":"gpt-5.1",
 "prompt_tokens":1385,"completion_tokens":145,"total_tokens":1530,"finish_reason":"stop","latency_ms":3034.8,
 "estimated_cost_usd":0.00318,"temperature":0.0,"top_p":1.0,"max_tokens":500,"reasoning_effort":"none"}
```

Tokens are also returned in every `/ai/chat` response (`usage`), stored per request in the audit log, and summarised by `GET /ai/usage` (shown in the admin console under **Tokens & cost**). See it with `docker compose logs ai-assistant-service | findstr "llm chat call"`.

## 3. Input limit

**Maximum input: 2,000 characters and 512 tokens per question** (`MAX_INPUT_CHARS`, `MAX_INPUT_TOKENS`). Longer input is **rejected** with `413 INPUT_TOO_LARGE`, not truncated, because cutting a question can silently change its meaning (for example, losing "…not including GST?"). Real customer questions are 10 to 40 tokens; the longest in our evaluation set is 22. The limit also blocks "prompt stuffing" attacks and keeps cost bounded.

## 4. Generation parameters (configurable per task, via environment variables)

| Parameter | Policy Q&A (RAG) | Transaction explanation | Why |
|---|---|---|---|
| `temperature` | **0.0** (`RAG_TEMPERATURE`) | **0.3** (`EXPLAIN_TEMPERATURE`) | Policy answers must be factual and repeatable. E2 showed 0.0 had the best accuracy (100%) and the most similar repeated answers; accuracy fell to 70% at 1.0. Explanations benefit from slightly more natural wording but must still not invent data (the data comes only from tools) |
| `top_p` | 1.0 | 1.0 | Only one sampling control is changed at a time. Temperature already controls randomness |
| `max_tokens` (sent as `max_completion_tokens` for GPT-5.1) | **500** | **600** | Measured completions average about 140 tokens for policy answers and about 230 for explanations. The cap leaves headroom for multi-part answers (the loan question uses about 270) and bounds cost if the model rambles |
| `reasoning_effort` | none | none | Lowest latency and cost, and it enables temperature control |

Admins can override these per request (`options` in `/ai/chat`), which is how the experiments vary one parameter at a time.

## 5. Cost per 1,000 questions

Pricing used (USD per 1M tokens, Azure OpenAI Global Standard list price at the time of writing; **check the Azure pricing page for your region**): GPT-5.1 input **$1.25**, output **$10.00**; text-embedding-3-small **$0.02**. These are configured in `.env` (`PRICE_*`).

**Policy Q&A, final configuration** (measured in the FINAL confirmation run, 2 × 12 questions):

| Item | Tokens per question | Cost per question |
|---|---|---|
| Prompt (system prompt, context of up to 4 chunks of about 300 tokens, question) | 1,306 | 1,306 × $1.25 / 1M = $0.00163 |
| Completion (JSON answer) | about 140 | 140 × $10 / 1M = $0.00140 |
| Query embedding | about 12 | negligible ($0.0000002) |
| **Total** | | **about $0.0030 per question, so about $2.84–$3.02 per 1,000 questions** |

Requests answered "not found" below the threshold cost only the embedding (about $0.0000002), and guardrail refusals cost **$0** because no model is called.

**Transaction explanation:** 2 chat calls (tool request, then final answer). Average 1,472 prompt and 232 completion tokens, so **about $4.17 per 1,000 questions** (live audit data, `GET /ai/usage`).

**One-off ingestion:** 6 documents, 13 chunks, about 4,000 embedding tokens, so less than $0.0001.

**How the token logs changed design decisions:**
1. Output tokens cost 8 times as much as input tokens, so we kept answers short (a word limit in the prompt) and set `max_tokens=500`.
2. The few-shot prompt v3 added about 420 prompt tokens per question (+28%) with no accuracy gain in E1, so we chose **v2** for production.
3. 300-token chunks cut prompt tokens from 1,904 to 1,306 (−31%) at equal accuracy (E3, FINAL), so the final chunk size is **300**.
4. The answer-only threshold path and the deterministic guardrails mean blocked or off-topic traffic costs almost nothing.
