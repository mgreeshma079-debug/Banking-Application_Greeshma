"""RAG pipeline tests with fake LLM + fake vector store: threshold, JSON validation, grounding, chunking."""
import json
from types import SimpleNamespace

from app.chunking import chunk_pages
from app.llm import Usage
from app.rag import NOT_FOUND_ANSWER, RagOptions, answer_question
from app.vectorstore import Hit


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.chat_calls = 0

    def embed(self, texts, purpose=""):
        return [[0.1, 0.2]] * len(texts), 7

    def chat(self, messages, **kw):
        self.chat_calls += 1
        return SimpleNamespace(content=self.replies.pop(0), usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120))


class FakeStore:
    def __init__(self, scores):
        self.scores = scores

    def search(self, collection, vector, top_k):
        return [Hit(score=s, id=str(i), payload={"document": "savings-account-terms.pdf", "page": 2, "page_start": 2, "page_end": 2,
                                                  "chunk_id": f"savings-account-terms.pdf#c000{i}", "blob_path": "bank-policies/savings-account-terms.pdf",
                                                  "text": "Metro and Urban branches - INR 10,000"}) for i, s in enumerate(self.scores)][:top_k]


def opts(**kw):
    o = RagOptions(top_k=4, threshold=0.5, prompt_version="v3", temperature=0.2, top_p=1.0, max_tokens=300, collection="t")
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def test_below_threshold_returns_not_found_without_calling_model():
    llm = FakeLLM([])
    r = answer_question(llm, FakeStore([0.31, 0.2]), "share price?", opts(), Usage())
    assert r.outcome == "NOT_FOUND" and r.answer == NOT_FOUND_ANSWER and llm.chat_calls == 0


def test_valid_json_answer_with_citation():
    reply = json.dumps({"answer_found": True, "answer": "INR 10,000 in metro branches.",
                        "sources": [{"document": "savings-account-terms.pdf", "page": 2}], "confidence": "high"})
    u = Usage()
    r = answer_question(FakeLLM([reply]), FakeStore([0.8]), "min balance?", opts(), u)
    assert r.outcome == "ANSWERED" and r.sources[0]["document"] == "savings-account-terms.pdf" and r.sources[0]["page"] == 2
    assert u.total_tokens == 120 and u.embedding_tokens == 7


def test_invented_source_is_dropped_and_answer_withheld():
    reply = json.dumps({"answer_found": True, "answer": "It is INR 1.", "sources": [{"document": "made-up.pdf", "page": 9}],
                        "confidence": "high"})
    r = answer_question(FakeLLM([reply]), FakeStore([0.8]), "min balance?", opts(), Usage())
    assert r.outcome == "NO_SOURCE_NO_ANSWER" and r.answer == NOT_FOUND_ANSWER


def test_invalid_json_is_repaired_once():
    good = json.dumps({"answer_found": True, "answer": "INR 10,000.", "sources": [{"document": "savings-account-terms.pdf", "page": 2}],
                       "confidence": "medium"})
    llm = FakeLLM(["not json at all", good])
    r = answer_question(llm, FakeStore([0.8]), "min balance?", opts(), Usage())
    assert r.outcome == "ANSWERED" and llm.chat_calls == 2 and r.format_valid is False


def test_schema_violation_after_repair_is_safe():
    llm = FakeLLM(['{"answer": "x"}', '{"answer": "still wrong"}'])
    r = answer_question(llm, FakeStore([0.8]), "q", opts(), Usage())
    assert r.outcome == "INVALID_OUTPUT" and r.answer == NOT_FOUND_ANSWER


def test_model_says_not_found():
    reply = json.dumps({"answer_found": False, "answer": "Not in documents", "sources": [], "confidence": "low"})
    r = answer_question(FakeLLM([reply]), FakeStore([0.6]), "q", opts(), Usage())
    assert r.outcome == "NOT_FOUND"


def test_chunking_overlap_and_page_metadata():
    pages = [(1, "Alpha sentence. " * 200), (2, "Beta sentence. " * 200)]
    chunks = chunk_pages(pages, size=300, overlap=50)
    assert len(chunks) >= 3
    assert chunks[0].page_start == 1 and chunks[-1].page_end == 2
    assert all(c.token_count <= 300 for c in chunks)
    # overlap: end of chunk N appears at start of chunk N+1
    assert chunks[0].text[-40:].split()[-1] in chunks[1].text
