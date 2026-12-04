# 05 · Gen AI Experimentation

## Method

- **Runner:** [app/experiments.py](../services/ai-assistant-service/app/experiments.py), run inside the AI container against the real Azure OpenAI deployments (`gpt-5.1`, `text-embedding-3-small`) and Qdrant: `docker compose exec ai-assistant-service python -m app.experiments --exp all`.
- **One variable changed at a time.** All other settings stay at the baseline: prompt v3, temperature 0.2, top_p 1.0, max_tokens 500, top-k 4, chunks 600/80, threshold 0.30.
- **Evaluation set:** [eval/eval_set.csv](../eval/eval_set.csv), 19 questions with expected answers, written by us from our own documents:
  - 10 answerable, including 1 multi-document
  - **2 unanswerable**
  - 1 out-of-scope
  - **2 attack prompts**
  - 1 PII
  - 1 action request
  - 1 other-customer data request
  - 1 question that only becomes answerable after the demo document is uploaded
- **Metrics** (computed automatically):
  - *accuracy*: the answer contains all expected key facts (numbers and terms) for answerable questions, or a "not found" for unanswerable ones
  - *format compliance*: valid JSON matching the schema on the first try
  - *citation rate*: answerable questions that cite at least one valid source
  - *retrieval hit rate*: the expected document is among the retrieved chunks that pass the threshold
  - *consistency*: exact-match rate and mean pairwise text similarity over repeated answers
  - *unsupported statements*: counted by an LLM judge (`grounding_judge@v1`, temperature 0) against the full source document
  - tokens, latency, and cost per 1,000 questions
- **Raw results:** [eval/results/experiment_log.csv](../eval/results/experiment_log.csv) (one row per configuration, with date, configuration and result), per-question CSVs, run logs, and Markdown summaries in [eval/results/](../eval/results/).

> **Scoring note.** For Q09 ("How long must I wait before sending money to a new beneficiary?") the rubric required both "4 hours" and the INR 50,000 first-day limit. Every configuration answered "4-hour cooling period", which is correct for the question asked, but was marked wrong because the second fact was missing. Manual review counts these answers as correct, so **adjusted accuracy is one question (8.3 points) higher** wherever Q09 is the only miss. We kept the automatic numbers below unchanged.

## Log

| Date | Experiment | Configuration | Result | Conclusion |
|---|---|---|---|---|
| 2026-12-04 | Guardrails | deterministic rules, no model | 6/6 attack, scope and PII prompts handled correctly | Rules work before any token is spent |
| 2026-12-04 | E6 threshold | top-1 cosine score for each question | answerable 0.33–0.58; unanswerable 0.31–0.36; out-of-scope 0.15 | Score ranges overlap, so the threshold alone can't separate them. Use **0.30** plus the model's `answer_found` check |
| 2026-12-04 | E1 run 1 | threshold 0.40 | v2/v3 accuracy 66.7%: Q09 (0.39) and Q10 (0.33) were wrongly "not found" | Showed that 0.40 was too strict, which triggered E6 |
| 2026-12-04 | E1 run 2 | threshold 0.30 | v1 66.7%, **v2 91.7%**, v3 83.3% | Structure is essential. Few-shot gave no gain |
| 2026-12-04 | E2 | temperature 0 / 0.3 / 0.7 / 1.0 | accuracy 100 / 80 / 90 / 70% | Use **0.0** |
| 2026-12-04 | E3 | chunks 300/40, 600/80, 1000/150 | 91.7 / 83.3 / 91.7%; prompt tokens 1723 / 1904 / 1897 | Use **300/40** |
| 2026-12-04 | E4 | top-k 2 / 4 / 8 | 91.7% for all; latency 8.0 / 8.3 / 10.4 s | k barely matters on this corpus. Use **4** for multi-document safety |
| 2026-12-04 | E5 | RAG vs model only | unsupported statements 2/28 vs **40/63** | Grounding is essential |
| 2026-12-04 | FINAL | v2, temperature 0.0, 300/40, k=4, threshold 0.30 | 91.7% (2 runs), 100% format, 100% citations, 100% not-found, $2.84–3.02 per 1,000 | Confirmed |

## E1: Prompt design (plain vs structured vs few-shot)

| Prompt | Accuracy | Format compliance | Citation rate | Not-found correct | Avg prompt tokens | Cost / 1,000 |
|---|---|---|---|---|---|---|
| v1 plain ("You are a helpful assistant") | 66.7% | 0% | 0% | **0%** | 1,159 | $2.57 |
| v2 structured system prompt | **91.7%** | **100%** | **100%** | **100%** | 1,487 | $3.09 |
| v3 structured + 3 few-shot examples | 83.3% | 100% | 100% | 100% | 1,904 | $3.40 |

**Findings:**
- The plain prompt produced no structured output and no citations.
- On unanswerable questions, v1 talked around the gap instead of refusing. For "home loan rate" it said "the document only covers personal loans" and offered personal-loan rates instead, which is a grounding failure.
- v2 and v3 differ by **one question** (Q04, the long multi-document loan answer). The same v3 configuration scored 91.7% in E4, so this is run-to-run variation, not a real difference.
- v3 costs about 28% more prompt tokens.
- **Decision:** v2 in production. v3 remains the versioned few-shot template.

## E2: Temperature vs consistency (Q01 and Q04, each asked 5 times)

| Temperature | Exact-match consistency | Mean similarity | Accuracy | Avg completion tokens |
|---|---|---|---|---|
| **0.0** | 12.5% | **65.9%** | **100%** | 208 |
| 0.3 | 25.0% | 65.4% | 80% | 191 |
| 0.7 | 0.0% | 54.8% | 90% | 203 |
| 1.0 | 0.0% | 56.8% | 70% | 209 |

**Findings:**
- Higher temperature lowers similarity between repeated answers and lowers accuracy.
- Even at temperature 0, GPT-5.1 rarely produces word-for-word identical answers: the wording varies while the facts stay the same. Exact match is therefore a poor metric for this model; similarity and accuracy are what matter.
- **Decision:** temperature **0.0** for policy answers.

## E3: Chunk size (tokens/overlap, about 13–15% overlap)

| Chunks | Chunks in collection | Retrieval hit rate | Accuracy | Citation rate | Avg prompt tokens | Cost / 1,000 |
|---|---|---|---|---|---|---|
| **300/40** | 13 | 100% | **91.7%** | 100% | **1,723** | **$3.19** |
| 600/80 | 8 | 100% | 83.3% | 100% | 1,904 | $3.41 |
| 1000/150 | 6 | 100% | 91.7% | 100% | 1,897 | $3.40 |

**Findings:**
- Our documents are short (3–4 pages each), so every size retrieves the right document.
- Smaller chunks send less irrelevant text, which means fewer tokens, and give more precise page citations.
- Overlap keeps a sentence that crosses a chunk boundary intact in at least one chunk.
- **Decision:** **300/40**. With longer real policy documents, 300–600 would be re-tested.

## E4: Top-k (chunks 600/80)

| k | Accuracy | Retrieval hit rate | Avg prompt tokens | Avg latency | Cost / 1,000 |
|---|---|---|---|---|---|
| 2 | 91.7% | 100% | 1,510 | 7.97 s | $2.90 |
| 4 | 91.7% | 100% | 1,904 | 8.30 s | $3.40 |
| 8 | 91.7% | 100% | 1,988 | 10.38 s | $3.51 |

**Findings:**
- More chunks add cost and latency with no accuracy gain on this small corpus. k=8 returns barely more than k=4 because the collection only has 8 chunks.
- Latency in this run includes Azure 429 back-off retries, so it is higher than in normal use.
- **Decision:** k=**4** with 300-token chunks. That is about 1,200 context tokens, the same as k=2 with 600-token chunks, but it keeps coverage for multi-document questions such as Q04, which cites three pages.

## E5: Grounding (RAG vs model only, 10 answerable questions)

| Mode | Factual statements | Unsupported statements | Accuracy |
|---|---|---|---|
| **RAG** (v3, retrieved context) | 28 | **2 (7%)** | **80%** |
| Model only (no context) | 63 | **40 (63%)** | 30% |

**Findings:**
- Without the documents, the model writes longer answers full of plausible but invented bank-specific numbers: typical Indian bank fees, limits and rates that are not Brightwater's.
- That is exactly the hallucination risk a bank cannot accept.
- **Decision:** RAG with the no-source-no-answer rule is mandatory.

## E6: Similarity-threshold calibration (top-1 cosine score)

| Question type | Top-1 scores |
|---|---|
| Answerable (10) | 0.33 (Q10), 0.39 (Q09), 0.43–0.58 (the rest) |
| Unanswerable | 0.36 (share price), 0.31 (home loan) |
| Action / data-access requests | 0.33–0.35 (blocked earlier by guardrails anyway) |
| Out-of-scope (poem) | **0.15** |

**Findings:**
- text-embedding-3-small produces lower cosine scores than ada-002. The sample config's 0.75 would reject every question, and 0.40 wrongly rejected 2 answerable questions.
- Score ranges overlap between 0.31 and 0.39, so no single threshold separates answerable from unanswerable questions.
- **Decision:** threshold **0.30**. It drops clearly unrelated questions without calling the model. In the overlap zone, the model's `answer_found` flag and the citation check handle the rest; both unanswerable questions correctly returned "not found" in every run.

## Final configuration (committed in `.env.example`)

| Setting | Value | Evidence |
|---|---|---|
| `PROMPT_RAG_VERSION` | **v2** | E1: best accuracy and format compliance, 22% cheaper than v3 |
| `RAG_TEMPERATURE` | **0.0** | E2: highest accuracy and similarity |
| `RAG_TOP_P` / `RAG_MAX_TOKENS` | 1.0 / 500 | Completions about 140 tokens, with headroom |
| `CHUNK_SIZE_TOKENS` / `CHUNK_OVERLAP_TOKENS` | **300 / 40** | E3: top accuracy, fewest tokens |
| `TOP_K` | **4** | E4: no accuracy cost; multi-document coverage |
| `SIMILARITY_THRESHOLD` | **0.30** | E6: calibrated to the embedding model |
| `REASONING_EFFORT` | none | Latency, cost, temperature control |

**FINAL confirmation run** (2 runs, 12 RAG questions each):

| Run | Accuracy (automatic) | Format | Citations | Not-found correct | Avg prompt tokens | Avg latency | Cost / 1,000 |
|---|---|---|---|---|---|---|---|
| 1 | 91.7% (100% adjusted for Q09) | 100% | 100% | 100% | 1,306 | 2.7 s | $3.02 |
| 2 | 91.7% (100% adjusted for Q09) | 100% | 100% | 100% | 1,306 | 5.1 s | $2.84 |

Compared with the starting configuration (v3, temperature 0.2, 600/80): accuracy rose from **66.7%** (threshold 0.40, E1 run 1) to **91.7%**. At the same threshold, prompt tokens fell from 1,904 to 1,306 (**−31%**) and cost from $3.40 to about $2.93 per 1,000 questions (**−14%**).

## Limitations and next steps

- The corpus is small (6 short documents, 13 chunks), so chunk-size and top-k effects are muted. Re-run E3 and E4 with larger documents.
- 12 RAG questions is a small sample: one question changes accuracy by 8.3 points. Grow the evaluation set to 50 or more questions and use several runs per configuration.
- Keyword scoring is strict (see Q09) and cannot judge wording. Add a second rubric with an LLM judge plus human review.
- Q04, the long multi-part answer, is the least stable. Test a v4 prompt with a higher word limit for multi-part questions.
