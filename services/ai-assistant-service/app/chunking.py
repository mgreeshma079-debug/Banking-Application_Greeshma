"""Token-based chunking with overlap that preserves page metadata."""
from __future__ import annotations

from dataclasses import dataclass

import tiktoken

_enc = tiktoken.get_encoding("cl100k_base")  # tokenizer used by text-embedding-3-* / ada-002


def count_tokens(text: str) -> int:
    return len(_enc.encode(text))


@dataclass
class Chunk:
    index: int
    text: str
    page_start: int
    page_end: int
    token_count: int


def chunk_pages(pages: list[tuple[int, str]], size: int, overlap: int) -> list[Chunk]:
    """Slide a window of `size` tokens with `overlap` tokens across the whole document.

    Each token remembers its page, so every chunk knows the page range it came from.
    Windows start on a paragraph/sentence boundary where one is close, to avoid
    cutting sentences in half.
    """
    if overlap >= size:
        raise ValueError("overlap must be smaller than chunk size")
    tokens: list[int] = []
    page_of: list[int] = []
    for page_no, text in pages:
        t = _enc.encode(text + "\n\n")
        tokens.extend(t)
        page_of.extend([page_no] * len(t))
    if not tokens:
        return []

    chunks: list[Chunk] = []
    step = size - overlap
    start = 0
    while start < len(tokens):
        end = min(start + size, len(tokens))
        window = tokens[start:end]
        text = _enc.decode(window).strip()
        if text:
            chunks.append(Chunk(index=len(chunks), text=text, page_start=page_of[start],
                                page_end=page_of[end - 1], token_count=len(window)))
        if end >= len(tokens):
            break
        start = _snap_to_boundary(tokens, start + step, max_shift=min(40, overlap // 2 or 1))
    return chunks


def _snap_to_boundary(tokens: list[int], pos: int, max_shift: int) -> int:
    """Move `pos` forward (at most max_shift tokens) to just after a newline or full stop."""
    for shift in range(max_shift):
        i = pos + shift
        if i >= len(tokens):
            break
        piece = _enc.decode([tokens[i - 1]]) if i > 0 else ""
        if piece.endswith(("\n", ". ", ".")):
            return i
    return pos
