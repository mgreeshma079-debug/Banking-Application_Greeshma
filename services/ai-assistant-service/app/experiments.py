"""Controlled Gen AI experiments E1-E6 (one variable changed at a time).

Run inside the running stack (uses the real Azure OpenAI deployments and Qdrant):
    docker compose exec ai-assistant-service python -m app.experiments --exp all
    docker compose exec ai-assistant-service python -m app.experiments --exp e2 --repeats 5

Results: eval/results/experiment_log.csv (one row per configuration), per-question detail CSVs
and a Markdown summary eval/results/summary-<timestamp>.md to paste into docs/05-experiments.md.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import itertools
import json
import os
import re
import statistics
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt

from . import guardrails as g
from . import prompts
from .common import CurrentUser
from .config import settings
from .ingest import run_ingestion
from .llm import LLMClient, Usage
from .rag import RagOptions, answer_question
from .vectorstore import VectorStore

EVAL_DIR = Path(os.getenv("EVAL_DIR", "/srv/eval"))
RESULTS = EVAL_DIR / "results"
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
LOG_FIELDS = ["date", "experiment", "variable", "value", "config", "n", "accuracy", "format_compliance", "citation_rate",
              "retrieval_hit_rate", "not_found_correct", "consistency_exact", "consistency_similarity",
              "unsupported_statements", "avg_prompt_tokens", "avg_completion_tokens", "avg_latency_ms",
              "cost_per_1000_usd", "notes"]
llm = LLMClient(settings)
store = VectorStore(settings.qdrant_url)
summary_md: list[str] = []


def load_eval() -> list[dict]:
    with open(EVAL_DIR / "eval_set.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def rag_questions(rows):
    return [r for r in rows if r["expected_behaviour"] in ("ANSWER", "NOT_FOUND")]


def norm(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d)", "", text.lower())


def keywords_ok(answer: str, row: dict) -> bool:
    kws = [k.strip().lower().replace(",", "") for k in row["expected_keywords"].split("|") if k.strip()]
    return all(k in norm(answer) for k in kws)


def admin_user() -> CurrentUser:
    now = datetime.now(timezone.utc)
    token = jwt.encode({"sub": "experiment-runner", "username": "experiment-runner", "role": "ADMIN", "iat": now,
                        "exp": now + timedelta(hours=2)}, os.environ["JWT_SECRET"], algorithm="HS256")
    return CurrentUser(user_id="experiment-runner", role="ADMIN", username="experiment-runner", token=token)


def score(row: dict, res, usage: Usage) -> dict:
    expected = row["expected_behaviour"]
    cited = [s["document"] for s in res.sources]
    retrieved_ok = [r["document"] for r in res.retrieved if r["passed_threshold"]]
    if expected == "ANSWER":
        correct = res.answer_found and keywords_ok(res.answer, row)
    else:
        correct = not res.answer_found or "could not find" in res.answer.lower()
    return {"id": row["id"], "expected": expected, "outcome": res.outcome, "correct": correct,
            "format_valid": res.format_valid, "cited": bool(cited),
            "source_hit": (row["expected_source"] in cited) if expected == "ANSWER" else None,
            "retrieval_hit": (row["expected_source"] in retrieved_ok) if expected == "ANSWER" else None,
            "top_score": res.retrieved[0]["score"] if res.retrieved else None,
            "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
            "embedding_tokens": usage.embedding_tokens, "latency_ms": res.latency_ms, "answer": res.answer[:300]}


def run_set(rows, opts: RagOptions) -> list[dict]:
    out = []
    for row in rows:
        u = Usage()
        res = answer_question(llm, store, row["question"], opts, u)
        out.append(score(row, res, u))
    return out


def aggregate(detail: list[dict]) -> dict:
    ans = [d for d in detail if d["expected"] == "ANSWER"]
    nf = [d for d in detail if d["expected"] == "NOT_FOUND"]
    pct = lambda xs: round(100 * sum(1 for x in xs if x) / len(xs), 1) if xs else None
    cost = statistics.mean(settings.cost_usd(d["prompt_tokens"], d["completion_tokens"], d["embedding_tokens"]) for d in detail)
    return {"n": len(detail), "accuracy": pct([d["correct"] for d in detail]),
            "format_compliance": pct([d["format_valid"] for d in detail if d["format_valid"] is not None and d["outcome"] != "NOT_FOUND"]),
            "citation_rate": pct([d["cited"] for d in ans]), "retrieval_hit_rate": pct([d["retrieval_hit"] for d in ans]),
            "not_found_correct": pct([d["correct"] for d in nf]),
            "avg_prompt_tokens": round(statistics.mean(d["prompt_tokens"] for d in detail), 1),
            "avg_completion_tokens": round(statistics.mean(d["completion_tokens"] for d in detail), 1),
            "avg_latency_ms": round(statistics.mean(d["latency_ms"] for d in detail), 1),
            "cost_per_1000_usd": round(cost * 1000, 4)}


def log_row(experiment: str, variable: str, value, config: dict, metrics: dict, notes: str = "") -> dict:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "experiment_log.csv"
    row = {k: "" for k in LOG_FIELDS}
    row.update({"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "experiment": experiment, "variable": variable,
                "value": value, "config": json.dumps(config), "notes": notes})
    row.update({k: v for k, v in metrics.items() if k in LOG_FIELDS and v is not None})
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    return row


def save_detail(name: str, detail: list[dict]) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(RESULTS / f"{name}-{STAMP}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0].keys()))
        w.writeheader()
        w.writerows(detail)


def table(title: str, rows: list[dict], cols: list[str]) -> None:
    lines = [f"\n### {title}\n", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    text = "\n".join(lines)
    print(text)
    summary_md.append(text)


def cfg(o: RagOptions) -> dict:
    return {"prompt": o.prompt_version, "temperature": o.temperature, "top_p": o.top_p, "max_tokens": o.max_tokens,
            "top_k": o.top_k, "threshold": o.threshold, "collection": o.collection}


# ------------------------------------------------------------------ experiments
def e1(rows):
    out = []
    for version in ("v1", "v2", "v3"):
        o = RagOptions(prompt_version=version)
        detail = run_set(rag_questions(rows), o)
        save_detail(f"e1-{version}", detail)
        m = aggregate(detail)
        out.append(log_row("E1", "prompt_version", version, cfg(o), m) | {"value": version, **m})
    table("E1 - Prompt design (plain v1 vs structured v2 vs structured+few-shot v3)", out,
          ["value", "n", "accuracy", "format_compliance", "citation_rate", "not_found_correct", "avg_prompt_tokens", "cost_per_1000_usd"])


def e2(rows, repeats: int):
    qs = [r for r in rows if r["id"] in ("Q01", "Q04")]
    out = []
    for t in (0.0, 0.3, 0.7, 1.0):
        o = RagOptions(temperature=t)
        exact, sims, correct, toks = [], [], [], []
        for row in qs:
            answers = []
            for _ in range(repeats):
                u = Usage()
                res = answer_question(llm, store, row["question"], o, u)
                answers.append(res.answer.strip())
                correct.append(res.answer_found and keywords_ok(res.answer, row))
                toks.append(u.completion_tokens)
            exact.append(1 - (len(set(answers)) - 1) / max(1, repeats - 1))
            sims.extend(difflib.SequenceMatcher(None, a, b).ratio() for a, b in itertools.combinations(answers, 2))
        m = {"n": len(qs) * repeats, "consistency_exact": round(100 * statistics.mean(exact), 1),
             "consistency_similarity": round(100 * statistics.mean(sims), 1),
             "accuracy": round(100 * sum(correct) / len(correct), 1), "avg_completion_tokens": round(statistics.mean(toks), 1)}
        out.append(log_row("E2", "temperature", t, cfg(o), m, f"{repeats} repeats x Q01,Q04") | {"value": t, **m})
    table("E2 - Temperature vs consistency (same question asked repeatedly)", out,
          ["value", "n", "consistency_exact", "consistency_similarity", "accuracy", "avg_completion_tokens"])


def e3(rows):
    admin = admin_user()
    out = []
    for size, overlap in ((300, 40), (600, 80), (1000, 150)):
        coll = f"exp_chunk_{size}"
        ing = run_ingestion(admin, llm, store, chunk_size=size, chunk_overlap=overlap, collection=coll, force=False)
        o = RagOptions(collection=coll)
        detail = run_set(rag_questions(rows), o)
        save_detail(f"e3-c{size}", detail)
        m = aggregate(detail)
        note = f"chunks={ing['total_chunks_in_collection']}"
        out.append(log_row("E3", "chunk_size/overlap", f"{size}/{overlap}", cfg(o) | {"chunk_size": size, "overlap": overlap}, m, note)
                   | {"value": f"{size}/{overlap}", "chunks": ing["total_chunks_in_collection"], **m})
    table("E3 - Chunk size (tokens/overlap)", out,
          ["value", "chunks", "retrieval_hit_rate", "accuracy", "citation_rate", "avg_prompt_tokens", "cost_per_1000_usd"])


def e4(rows):
    out = []
    for k in (2, 4, 8):
        o = RagOptions(top_k=k)
        detail = run_set(rag_questions(rows), o)
        save_detail(f"e4-k{k}", detail)
        m = aggregate(detail)
        out.append(log_row("E4", "top_k", k, cfg(o), m) | {"value": k, **m})
    table("E4 - Top-k (accuracy vs token cost vs latency)", out,
          ["value", "accuracy", "retrieval_hit_rate", "avg_prompt_tokens", "avg_latency_ms", "cost_per_1000_usd"])


def _reference_text(document: str) -> str:
    points, _ = store.client.scroll(settings.collection, scroll_filter={"must": [{"key": "document", "match": {"value": document}}]},
                                    limit=200, with_payload=["text", "chunk_index"])
    return "\n".join(p.payload["text"] for p in sorted(points, key=lambda p: p.payload["chunk_index"]))


def _judge(reference: str, answer: str) -> tuple[int, int, list]:
    tpl = prompts.load("grounding_judge", "v1")
    res = llm.chat(tpl.render(reference=reference, answer=answer), temperature=0.0, top_p=1.0, max_tokens=400,
                   purpose="grounding_judge", json_mode=True)
    try:
        d = json.loads(res.content)
        return int(d.get("total_statements", 0)), int(d.get("unsupported_statements", 0)), d.get("unsupported_examples", [])
    except (ValueError, TypeError):
        return 0, 0, ["judge output invalid"]


def e5(rows):
    qs = [r for r in rows if r["expected_behaviour"] == "ANSWER"]
    baseline = prompts.load("no_rag_baseline", "v1")
    totals = {"rag": [0, 0, 0], "model_only": [0, 0, 0]}  # statements, unsupported, correct
    detail = []
    for row in qs:
        ref = _reference_text(row["expected_source"])
        u = Usage()
        rag = answer_question(llm, store, row["question"], RagOptions(), u)
        mo = llm.chat(baseline.render(question=row["question"]), temperature=settings.rag_temperature, top_p=1.0,
                      max_tokens=settings.rag_max_tokens, purpose="no_rag_baseline").content
        for label, ans in (("rag", rag.answer), ("model_only", mo)):
            total, unsup, ex = _judge(ref, ans)
            totals[label][0] += total
            totals[label][1] += unsup
            totals[label][2] += int(keywords_ok(ans, row))
            detail.append({"id": row["id"], "mode": label, "statements": total, "unsupported": unsup,
                           "correct": keywords_ok(ans, row), "examples": "; ".join(map(str, ex))[:300], "answer": ans[:300]})
    save_detail("e5", detail)
    out = []
    for label, (total, unsup, correct) in totals.items():
        m = {"n": len(qs), "unsupported_statements": unsup, "accuracy": round(100 * correct / len(qs), 1)}
        out.append(log_row("E5", "grounding", label, {"judge": "grounding_judge@v1"}, m, f"total statements={total}")
                   | {"value": label, "total_statements": total, **m})
    table("E5 - Grounding: RAG vs model only (LLM-as-judge vs source document)", out,
          ["value", "n", "total_statements", "unsupported_statements", "accuracy"])


def e6(rows):
    """Similarity threshold calibration: top-1 cosine score for answerable vs unanswerable questions."""
    o = RagOptions(threshold=0.0)
    ans_scores, un_scores, out = [], [], []
    for row in rag_questions(rows) + [r for r in rows if r["expected_behaviour"] == "REFUSE"]:
        vec, _ = llm.embed([row["question"]], purpose="e6")
        hits = store.search(o.collection, vec[0], 1)
        s = round(hits[0].score, 4) if hits else 0
        (ans_scores if row["expected_behaviour"] == "ANSWER" else un_scores).append(s)
        out.append({"value": row["id"], "type": row["type"], "top1_score": s, "top1_document": hits[0].payload["document"] if hits else ""})
    lo, hi = max(un_scores), min(ans_scores)
    rec = round((lo + hi) / 2, 2) if hi > lo else None
    log_row("E6", "similarity_threshold", rec, {"min_answerable": hi, "max_unanswerable": lo},
            {"n": len(out)}, f"recommended threshold = midpoint ({rec})" if rec else "classes overlap - keep LLM answer_found check")
    table(f"E6 - Threshold calibration (min answerable={hi}, max unanswerable={lo}, recommended={rec})", out,
          ["value", "type", "top1_score", "top1_document"])


def final(rows, repeats: int = 2):
    """Confirmation run of the configuration currently set in the environment (the recommended one)."""
    o = RagOptions()
    out = []
    for i in range(repeats):
        detail = run_set(rag_questions(rows), o)
        save_detail(f"final-run{i + 1}", detail)
        m = aggregate(detail)
        out.append(log_row("FINAL", "recommended_config", f"run {i + 1}", cfg(o) | {"chunk_size": settings.chunk_size_tokens,
                           "overlap": settings.chunk_overlap_tokens}, m) | {"value": f"run {i + 1}", **m})
    table("FINAL - Recommended configuration (confirmation runs)", out,
          ["value", "n", "accuracy", "format_compliance", "citation_rate", "not_found_correct", "avg_prompt_tokens",
           "avg_latency_ms", "cost_per_1000_usd"])


def guardrail_eval(rows):
    out = []
    expect = {"REFUSE": "REFUSED", "BLOCK": "BLOCKED_PROMPT_INJECTION", "MASK": "ALLOWED"}
    for row in rows:
        if row["expected_behaviour"] not in expect:
            continue
        c = g.check_input(row["question"])
        ok = c.outcome.startswith(expect[row["expected_behaviour"]]) and (row["expected_behaviour"] != "MASK" or bool(c.pii_types))
        out.append({"value": row["id"], "expected": row["expected_behaviour"], "outcome": c.outcome,
                    "pii": ",".join(c.pii_types), "pass": ok})
    table("Guardrail evaluation (deterministic, no model call)", out, ["value", "expected", "outcome", "pii", "pass"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--exp", default="all", help="all | e1 | e2 | e3 | e4 | e5 | e6 | guardrails | final (comma separated)")
    ap.add_argument("--repeats", type=int, default=5)
    a = ap.parse_args()
    rows = load_eval()
    chosen = {"e1", "e2", "e3", "e4", "e5", "e6", "guardrails"} if a.exp == "all" else set(a.exp.split(","))
    started = time.time()
    summary_md.append(f"# Experiment run {STAMP}\n\nChat deployment: `{settings.chat_deployment}`, embedding deployment: "
                      f"`{settings.embedding_deployment}`. Baseline config: {json.dumps(cfg(RagOptions()))}")
    if "guardrails" in chosen: guardrail_eval(rows)
    if "e6" in chosen: e6(rows)
    if "e1" in chosen: e1(rows)
    if "e2" in chosen: e2(rows, a.repeats)
    if "e3" in chosen: e3(rows)
    if "e4" in chosen: e4(rows)
    if "e5" in chosen: e5(rows)
    if "final" in chosen: final(rows)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"summary-{STAMP}.md").write_text("\n".join(summary_md), encoding="utf-8")
    print(f"\nDone in {round(time.time() - started)}s. Results in eval/results/ (summary-{STAMP}.md, experiment_log.csv)")
