# Prompt template changelog

Prompts are versioned assets. A template is never edited in place once it has been used in an
experiment or in production. A change gets a new `vN.yaml` file and an entry here. The active
version is selected with environment variables (`PROMPT_RAG_VERSION`, `PROMPT_EXPLAIN_VERSION`),
and every audit-log row records the template name and version that produced the answer.

| Template | Version | Date | Change | Status |
|---|---|---|---|---|
| rag_answer | v1 | 2026-12-04 | Plain prompt with no rules (E1 baseline) | Experiment only |
| rag_answer | v2 | 2026-12-04 | Structured system prompt: role, scope, grounding rule, refusals, tone, JSON schema | **Production** (chosen from E1: best accuracy, lowest tokens) |
| rag_answer | v3 | 2026-12-04 | v2 plus 3 few-shot examples (direct, multi-source, not-in-context) | Available (few-shot template; +28% tokens, no gain in E1) |
| transaction_explainer | v1 | 2026-12-04 | Function-calling explainer scoped to the user's own accounts | **Production** |
| no_rag_baseline | v1 | 2026-12-04 | Model-only answer with no context (E5 baseline) | Experiment only |
| grounding_judge | v1 | 2026-12-04 | LLM-as-judge that counts unsupported statements (E5) | Evaluation only |

## Template format

```yaml
name: <template name>
version: vN
description: why this version exists
output: json | text          # json => response_format=json_object + schema validation
defaults: {temperature, top_p, max_tokens}   # documentation; runtime values come from env
system: |                    # role, scope, grounding rule, refusals, tone, output format
few_shot: [{user, assistant}]
user_template: |             # {{placeholders}} replaced literally, never str.format
```
