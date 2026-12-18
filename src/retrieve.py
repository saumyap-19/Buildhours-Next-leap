"""Phase 6: retrieve relevant chunks for a user question.

Embeds the question with the same configured MiniLM model, applies a scheme
filter when the question names a known scheme, and falls back to unfiltered
search when the filtered query returns nothing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.config import ROOT, Settings, load_config
from src.embed import embed_texts
from src.store import get_collection

SCHEME_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("large cap", re.compile(r"\blarge[\s-]*cap\b", re.IGNORECASE)),
    ("flexi cap", re.compile(r"\bflexi[\s-]*cap\b", re.IGNORECASE)),
    ("elss", re.compile(r"\b(?:elss|tax[\s-]*saver)\b", re.IGNORECASE)),
    ("mid cap", re.compile(r"\bmid[\s-]*cap\b", re.IGNORECASE)),
]


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    text: str
    source_url: str
    scheme_name: str
    section_label: str
    distance: float | None = None


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def load_last_updated(settings: Settings | None = None) -> str:
    """Read last_updated_from_sources from the load manifest."""
    settings = settings or load_config()
    manifest_path = settings.loaded_dir / "manifest.json"
    if not manifest_path.is_file():
        return "unknown"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    value = str(data.get("last_updated_from_sources") or "").strip()
    return value or "unknown"


def detect_scheme_name(question: str, settings: Settings | None = None) -> str | None:
    """Return configured scheme_name when the question names a known scheme."""
    settings = settings or load_config()
    question_lower = question.lower()

    matched_key: str | None = None
    for key, pattern in SCHEME_PATTERNS:
        if pattern.search(question_lower):
            matched_key = key
            break
    if not matched_key:
        return None

    # Map detected key to configured scheme name.
    key_to_name = {
        "large cap": "HDFC Large Cap Fund Direct Growth",
        "flexi cap": "HDFC Flexi Cap Direct Plan Growth",
        "elss": "HDFC ELSS Tax Saver Fund Direct Plan Growth",
        "mid cap": "HDFC Mid Cap Fund Direct Growth",
    }
    target = key_to_name[matched_key]
    for seed in settings.seeds:
        if seed.scheme_name == target:
            return seed.scheme_name
    # Fallback to target even if config drifted.
    return target


def _rows_to_chunks(result: dict[str, Any]) -> list[RetrievedChunk]:
    ids = result.get("ids") or [[]]
    docs = result.get("documents") or [[]]
    metas = result.get("metadatas") or [[]]
    dists = result.get("distances") or [[]]

    ids = ids[0] if ids and isinstance(ids[0], list) else ids
    docs = docs[0] if docs and isinstance(docs[0], list) else docs
    metas = metas[0] if metas and isinstance(metas[0], list) else metas
    dists = dists[0] if dists and isinstance(dists[0], list) else dists

    chunks: list[RetrievedChunk] = []
    for i, chunk_id in enumerate(ids):
        meta = metas[i] or {}
        text = docs[i] or ""
        if not str(text).strip():
            continue
        chunks.append(
            RetrievedChunk(
                chunk_id=str(chunk_id),
                text=str(text),
                source_url=str(meta.get("source_url") or ""),
                scheme_name=str(meta.get("scheme_name") or ""),
                section_label=str(meta.get("section_label") or ""),
                distance=float(dists[i]) if i < len(dists) and dists[i] is not None else None,
            )
        )
    return chunks


FACT_LABEL_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Expense Ratio", ("expense ratio", "total expense ratio", "ter", "expense")),
    ("Exit Load", ("exit load", "exit")),
    ("Minimum SIP", ("minimum sip", "min sip", "sip amount", "minimum investment", "lumpsum", "minimum")),
    ("Lock-in", ("lock-in", "lock in", "lockin", "elss lock")),
    ("Riskometer", ("riskometer", "risk level", "risk")),
    ("Benchmark", ("benchmark", "index")),
]


def _keyword_match(text: str, keyword: str) -> bool:
    """Match keyword safely.

    Short/plain tokens use word boundaries so 'ter' doesn't match 'riskometer'.
    Phrases/symbols use substring matching.
    """
    if re.fullmatch(r"[a-z0-9]+", keyword):
        return re.search(rf"\b{re.escape(keyword)}\b", text) is not None
    return keyword in text


def detect_requested_label(question: str) -> str | None:
    q = question.lower()
    for label, keywords in FACT_LABEL_KEYWORDS:
        if any(_keyword_match(q, k) for k in keywords):
            return label
    return None


def _score_chunk(question: str, chunk: RetrievedChunk, *, requested_label: str | None) -> float:
    q = question.lower()
    score = 0.0
    if requested_label and chunk.section_label.lower() == requested_label.lower():
        score += 5.0
    text_lower = chunk.text.lower()
    label_lower = chunk.section_label.lower()

    for label, keywords in FACT_LABEL_KEYWORDS:
        if any(_keyword_match(q, k) for k in keywords):
            if label.lower() == label_lower:
                score += 4.0
            if any(_keyword_match(text_lower, k) for k in keywords):
                score += 1.5

    # Prefer chunks that actually contain a number/percent/currency when question asks for a fact.
    if requested_label and any(ch.isdigit() for ch in chunk.text):
        score += 1.0
    if requested_label and ("%" in chunk.text or "₹" in chunk.text or "nil" in text_lower):
        score += 0.5

    # Mild preference for shorter fact-like chunks over long prose.
    if requested_label and len(chunk.text) <= 160:
        score += 0.25

    # Distance is cosine distance (lower is better) when present.
    if chunk.distance is not None:
        score += max(0.0, 1.0 - min(chunk.distance, 2.0))
    return score


def rerank_chunks(question: str, chunks: list[RetrievedChunk], *, top_k: int) -> list[RetrievedChunk]:
    requested_label = detect_requested_label(question)
    seen: set[str] = set()
    unique: list[RetrievedChunk] = []
    for chunk in chunks:
        if chunk.chunk_id in seen:
            continue
        seen.add(chunk.chunk_id)
        unique.append(chunk)

    ranked = sorted(
        unique,
        key=lambda c: (_score_chunk(question, c, requested_label=requested_label), -(c.distance or 0.0)),
        reverse=True,
    )
    return ranked[:top_k]


def retrieve(
    question: str,
    *,
    settings: Settings | None = None,
    top_k: int | None = None,
) -> dict[str, Any]:
    """Retrieve top-k chunks for a question.

    Returns a dict with query metadata and retrieved chunks. If the question names
    a scheme, a scheme-filtered search is attempted first, then fallback to
    unfiltered search when no results are returned.
    """
    settings = settings or load_config()
    top_k = top_k or settings.top_k
    question = (question or "").strip()
    if not question:
        raise ValueError("Question must not be empty")

    collection = get_collection(settings)
    if collection.count() == 0:
        return {
            "question": question,
            "scheme_filter": None,
            "used_filter": False,
            "fallback_used": False,
            "chunks": [],
            "empty_database": True,
        }

    query_embedding = embed_texts([question], settings=settings)[0]
    scheme_name = detect_scheme_name(question, settings=settings)

    requested_label = detect_requested_label(question)
    candidate_k = max(top_k, 8)

    def run_query(where: dict[str, Any] | None, n_results: int) -> list[RetrievedChunk]:
        kwargs: dict[str, Any] = {
            "query_embeddings": [query_embedding],
            "n_results": n_results,
            "include": ["documents", "metadatas", "distances"],
        }
        if where:
            kwargs["where"] = where
        result = collection.query(**kwargs)
        return _rows_to_chunks(result)

    chunks: list[RetrievedChunk] = []
    used_filter = False
    fallback_used = False
    if scheme_name:
        chunks = run_query({"scheme_name": scheme_name}, candidate_k)
        # If the question asks for a known fact, also fetch that exact fact chunk for the scheme.
        if requested_label:
            try:
                fact = collection.get(
                    where={"$and": [{"scheme_name": scheme_name}, {"section_label": requested_label}]},
                    include=["documents", "metadatas"],
                )
                fact_chunks = []
                for i, cid in enumerate(fact.get("ids") or []):
                    meta = (fact.get("metadatas") or [])[i] or {}
                    doc = (fact.get("documents") or [])[i] or ""
                    if str(doc).strip():
                        fact_chunks.append(RetrievedChunk(str(cid), str(doc), str(meta.get("source_url") or ""), str(meta.get("scheme_name") or ""), str(meta.get("section_label") or ""), None))
                # Merge fact chunks first; rerank will keep them on top.
                chunks = fact_chunks + chunks
            except Exception:
                pass
        used_filter = True
        if not chunks:
            chunks = run_query(None, candidate_k)
            fallback_used = True
    else:
        chunks = run_query(None, candidate_k)

    chunks = rerank_chunks(question, chunks, top_k=top_k)

    return {
        "question": question,
        "scheme_filter": scheme_name,
        "used_filter": used_filter,
        "fallback_used": fallback_used,
        "chunks": chunks,
        "empty_database": False,
    }


def format_chunks_for_prompt(chunks: list[RetrievedChunk]) -> str:
    """Format retrieved chunks as grounded context for the model."""
    lines: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        lines.append(
            "\n".join(
                [
                    f"[Chunk {idx}]",
                    f"Scheme: {chunk.scheme_name}",
                    f"Section: {chunk.section_label}",
                    f"Source URL: {chunk.source_url}",
                    f"Text: {chunk.text}",
                ]
            )
        )
    return "\n\n".join(lines)


def main() -> None:
    import sys

    question = " ".join(sys.argv[1:]).strip() or "What is the expense ratio of HDFC Large Cap Fund?"
    result = retrieve(question)
    print(f"Question: {result['question']}")
    print(f"Scheme filter: {result['scheme_filter']}")
    print(f"Used filter: {result['used_filter']}")
    print(f"Fallback used: {result['fallback_used']}")
    print(f"Chunks: {len(result['chunks'])}")
    for chunk in result["chunks"]:
        print("---")
        print(chunk.scheme_name, "|", chunk.section_label)
        print(chunk.source_url)
        print(chunk.text[:200])


if __name__ == "__main__":
    main()
