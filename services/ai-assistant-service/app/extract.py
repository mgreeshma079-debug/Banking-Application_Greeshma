"""Text extraction per page for PDF, DOCX and TXT/MD documents."""
from __future__ import annotations

import io
import re

from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfReader


def _clean(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pages(name: str, data: bytes) -> list[tuple[int, str]]:
    """Return [(page_number, text)] with 1-based page numbers."""
    lower = name.lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(data))
        pages = [(i + 1, _clean(p.extract_text() or "")) for i, p in enumerate(reader.pages)]
    elif lower.endswith(".docx"):
        pages = _docx_pages(data)
    else:  # .txt / .md - form feed (\f) separates pages if present
        text = data.decode("utf-8", errors="replace")
        pages = [(i + 1, _clean(t)) for i, t in enumerate(text.split("\f"))]
    return [(n, t) for n, t in pages if t]


def _docx_pages(data: bytes) -> list[tuple[int, str]]:
    """DOCX has no fixed pages; explicit page breaks (w:br type=page) delimit pages."""
    doc = Document(io.BytesIO(data))
    pages: list[list[str]] = [[]]
    for para in doc.paragraphs:
        for run in para.runs:
            for br in run._element.findall(qn("w:br")):
                if br.get(qn("w:type")) == "page":
                    pages.append([])
        if para.text.strip():
            pages[-1].append(para.text)
    for table in doc.tables:
        for row in table.rows:
            pages[-1].append(" | ".join(c.text.strip() for c in row.cells))
    return [(i + 1, _clean("\n".join(p))) for i, p in enumerate(pages)]
