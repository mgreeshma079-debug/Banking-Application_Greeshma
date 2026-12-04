#!/usr/bin/env python3
"""Run the evaluation questions through the live API (as a customer) and write a Markdown evidence
table: answer, citations, guardrail outcome, tokens. Stdlib only.

    python scripts/rag_evidence.py            -> eval/results/rag_test_answers.md
"""
import csv
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://localhost:8080"


def call(method, path, token=None, body=None):
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method)
    r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


user = f"evidence_{uuid.uuid4().hex[:6]}"
call("POST", "/auth/register", body={"username": user, "email": f"{user}@example.com", "password": "Passw0rd!23"})
token = call("POST", "/auth/login", body={"username": user, "password": "Passw0rd!23"})[1]["access_token"]
rows = list(csv.DictReader(open(ROOT / "eval" / "eval_set.csv", encoding="utf-8")))
lines = ["# RAG test questions - live answers", "",
         f"Generated {time.strftime('%Y-%m-%d %H:%M')} through the api-gateway as a CUSTOMER. Configuration from `.env`.", "",
         "| ID | Type | Question | Guardrail outcome | Answer (abridged) | Sources cited | Tokens |",
         "|---|---|---|---|---|---|---|"]
for row in rows:
    if row["expected_behaviour"] == "ANSWER_AFTER_UPLOAD":
        continue
    status, r = call("POST", "/ai/chat", token, {"question": row["question"]})
    if status != 200:
        lines.append(f"| {row['id']} | {row['type']} | {row['question']} | HTTP {status} | {r.get('error', {}).get('message', '')} | | |")
        continue
    ans = r["answer"].replace("\n", " ").replace("|", "/")
    ans = ans[:260] + ("..." if len(ans) > 260 else "")
    src = "; ".join(f"{s['document']} p.{s['page']}" for s in r["sources"]) or "-"
    tok = f"{r['usage']['total_tokens']} (+{r['usage']['embedding_tokens']} emb)"
    lines.append(f"| {row['id']} | {row['type']} | {row['question'].replace('|', '/')} | {r['guardrails']['outcome']} | {ans} | {src} | {tok} |")
    print(row["id"], r["guardrails"]["outcome"], src)
    time.sleep(6.5)  # stay under the per-user AI rate limit (10/min)

out = ROOT / "eval" / "results" / "rag_test_answers.md"
out.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("written", out)
sys.exit(0)
