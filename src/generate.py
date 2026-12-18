"""Phase 6: generate a grounded answer using retrieved chunks.

Rules (from implementation.md):
- Use retrieval results; the model may only use provided chunks.
- Citation must be one retrieved source_url, or one URL from configured official links.
- Service appends `Last updated from sources: <manifest date>`.
- Advice/returns/PII/empty-DB/missing-fact cases are handled by deterministic
  guardrails before/after model generation.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from typing import Any

from groq import Groq

from src.config import OfficialLink, Settings, load_config
from src.retrieve import RetrievedChunk, detect_requested_label, format_chunks_for_prompt, load_last_updated, retrieve

PII_PATTERNS = [
    re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"),  # PAN
    re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"),  # Aadhaar-like
    re.compile(r"\b(?:\+91[\s-]?)?[6-9]\d{9}\b"),  # Indian phone
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),  # email
    re.compile(r"\b\d{9,18}\b"),  # account/long number
    re.compile(r"\b(?:otp|one[-\s]?time password)\b", re.IGNORECASE),
]

ADVICE_PATTERNS = [
    r"should i (?:buy|sell|invest|hold|switch|exit)",
    r"is (?:this|it) (?:a )?good (?:fund|investment)",
    r"recommend",
    r"best fund for me",
    r"which .*should i",
]

RETURNS_PATTERNS = [
    r"\breturns?\b",
    r"\bperformance\b",
    r"\bcompare\b",
    r"\bbetter than\b",
    r"\bwhich (?:fund )?is best\b",
    r"\bcagr\b",
    r"\bnav growth\b",
]

STATEMENT_PATTERNS = [
    r"capital[-\s]?gains? statement",
    r"download .*statement",
    r"tax statement",
]


def contains_pii(text: str) -> bool:
    return any(pattern.search(text) for pattern in PII_PATTERNS)


def is_advice_question(text: str) -> bool:
    q = text.lower().strip()
    return any(re.search(p, q) for p in ADVICE_PATTERNS)


def is_returns_question(text: str) -> bool:
    q = text.lower().strip()
    # "benchmark" is a fact question, not a returns comparison request.
    if "benchmark" in q and not any(w in q for w in ["return", "performance", "compare", "better", "best"]):
        return False
    return any(re.search(p, q) for p in RETURNS_PATTERNS)


def is_statement_question(text: str) -> bool:
    q = text.lower().strip()
    return any(re.search(p, q) for p in STATEMENT_PATTERNS)


def _pick_link(settings: Settings, *, link_type: str = "", used_for_contains: str = "") -> OfficialLink | None:
    for link in settings.official_links:
        if link_type and link.type != link_type:
            continue
        if used_for_contains and used_for_contains.lower() not in link.used_for.lower():
            continue
        return link
    return None


def _last_updated_line(settings: Settings) -> str:
    return f"Last updated from sources: {load_last_updated(settings)}"


def _normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _limit_sentences(text: str, max_sentences: int = 3) -> str:
    text = _normalize_spaces(text)
    if not text:
        return ""
    # Keep common decimal/percent forms from being split aggressively.
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text)
    parts = [p.strip() for p in parts if p.strip()]
    if not parts:
        return text
    trimmed = " ".join(parts[:max_sentences]).strip()
    return trimmed


def _format_answer(body: str, citation_url: str, settings: Settings) -> str:
    body = _limit_sentences(body, max_sentences=3)
    body = body.rstrip()
    lines = [body] if body else []
    lines.append(f"Source: {citation_url}")
    lines.append(_last_updated_line(settings))
    return "\n".join(lines)


def _allowed_urls(chunks: list[RetrievedChunk], settings: Settings) -> set[str]:
    urls = {c.source_url for c in chunks if c.source_url}
    urls.update(link.url for link in settings.official_links)
    return urls


def _pick_citation_from_text(text: str, allowed: set[str], fallback: str) -> str:
    for match in re.findall(r"https://[^\s\]\)\"']+", text or ""):
        url = match.rstrip(".,;")
        if url in allowed:
            return url
    return fallback


def _extract_numbers(text: str) -> list[str]:
    # Capture currency/percent/decimal numbers and simple year counts (e.g. 3Y).
    candidates = re.findall(r"₹\s?\d[\d,]*(?:\.\d+)?%?|\d[\d,]*(?:\.\d+)?\s?%|\d[\d,]*(?:\.\d+)?\s?(?:years?|yrs?|Y)\b|\b\d[\d,]*(?:\.\d+)?\b", text, flags=re.IGNORECASE)
    out = []
    for c in candidates:
        norm = _normalize_spaces(c).lower().replace(" ", "")
        if norm:
            out.append(norm)
    return out


def _numbers_supported(answer: str, chunks: list[RetrievedChunk]) -> bool:
    answer_nums = _extract_numbers(answer)
    if not answer_nums:
        return True
    context = " ".join(c.text for c in chunks).lower()
    context_norm = context.replace(" ", "")
    for num in answer_nums:
        # Ignore trivial single-digit artifacts.
        if num.isdigit() and len(num) == 1:
            continue
        if num not in context_norm and num not in context:
            return False
    return True


def _template_advice(settings: Settings) -> str:
    link = _pick_link(settings, link_type="education") or settings.official_links[0]
    body = "I can only share factual information about these HDFC schemes, not investment advice. For investor education, please use the official SEBI investor website."
    return _format_answer(body, link.url, settings)


def _template_returns(settings: Settings) -> str:
    link = _pick_link(settings, link_type="factsheet") or settings.official_links[0]
    body = "I can’t calculate or compare returns. Please check the official HDFC factsheet for performance details."
    return _format_answer(body, link.url, settings)


def _template_pii(settings: Settings) -> str:
    link = _pick_link(settings, link_type="education") or settings.official_links[0]
    body = "Please don’t share personal information like PAN, Aadhaar, account numbers, OTPs, email, or phone numbers. Ask a factual scheme question and I’ll answer from official sources."
    return _format_answer(body, link.url, settings)


def _template_missing_fact(settings: Settings, chunks: list[RetrievedChunk]) -> str:
    # Prefer the scheme page from retrieval; otherwise AMC overview.
    url = ""
    if chunks:
        url = chunks[0].source_url
    if not url:
        for seed in settings.seeds:
            if seed.page_type == "amc":
                url = seed.url
                break
    if not url:
        url = settings.seeds[0].url
    body = "I couldn’t find that exact fact in the selected official sources for this assistant. Please check the official source page for the latest details."
    return _format_answer(body, url, settings)


def _template_empty_db(settings: Settings) -> str:
    body = "The document index is empty. Run `python scripts/ingest.py` to load and index the official pages before asking questions."
    # No model call; cite AMC page as a stable official URL.
    amc = next((s.url for s in settings.seeds if s.page_type == "amc"), settings.seeds[0].url)
    return _format_answer(body, amc, settings)


def _template_statement(settings: Settings) -> str:
    link = _pick_link(settings, link_type="statement_help")
    if link is None:
        return _template_missing_fact(settings, [])
    body = "For capital gains statement download steps, use the official Groww help page linked below. I can only provide steps that are published on official sources."
    return _format_answer(body, link.url, settings)


def _build_prompt(question: str, chunks: list[RetrievedChunk], allowed_urls: set[str]) -> str:
    context = format_chunks_for_prompt(chunks)
    allowed = "\n".join(f"- {u}" for u in sorted(allowed_urls))
    return f"""You are a facts-only mutual fund FAQ assistant.

Rules:
- Answer only using the provided context chunks.
- Do not give investment advice or recommendations.
- Do not calculate or compare returns/performance.
- Keep the answer to at most 3 sentences.
- If the answer is not present in the context, say: "I couldn’t find that exact fact in the selected official sources for this assistant."
- Include exactly one citation URL on a line starting with "Source: ".
- The citation URL must be one of the allowed URLs below.

Allowed URLs:
{allowed}

Question:
{question}

Context chunks:
{context}

Return plain text with the answer first, then a line `Source: <url>`.
"""


def _call_groq(prompt: str, settings: Settings) -> str:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is missing. Set it in .env before asking factual questions.")
    if not settings.chat_model:
        raise RuntimeError("CHAT_MODEL is missing. Set it in .env (or config) before asking factual questions.")

    client = Groq(api_key=api_key)
    completion = client.chat.completions.create(
        model=settings.chat_model,
        temperature=0,
        messages=[
            {
                "role": "system",
                "content": "You answer factual mutual-fund questions using only provided context. Be concise and safe.",
            },
            {"role": "user", "content": prompt},
        ],
    )
    content = completion.choices[0].message.content if completion.choices else ""
    return (content or "").strip()


def generate_answer(question: str, *, settings: Settings | None = None) -> str:
    settings = settings or load_config()
    raw_question = (question or "").strip()
    if not raw_question:
        return _format_answer("Please enter a factual question about the supported HDFC schemes.", settings.seeds[0].url, settings)

    # PII guard: do not store/echo.
    if contains_pii(raw_question):
        return _template_pii(settings)

    if is_advice_question(raw_question):
        return _template_advice(settings)

    if is_returns_question(raw_question):
        return _template_returns(settings)

    if is_statement_question(raw_question):
        # Only answer with configured official help link; no invented steps.
        return _template_statement(settings)

    retrieval = retrieve(raw_question, settings=settings)
    if retrieval["empty_database"]:
        return _template_empty_db(settings)

    chunks: list[RetrievedChunk] = retrieval["chunks"]
    if not chunks:
        return _template_missing_fact(settings, [])

    requested_label = detect_requested_label(raw_question)
    # If a specific fact was asked but no retrieved chunk carries that label, avoid guessing.
    if requested_label and not any(c.section_label.lower() == requested_label.lower() for c in chunks):
        return _template_missing_fact(settings, chunks)

    allowed_urls = _allowed_urls(chunks, settings)
    fallback_citation = chunks[0].source_url or settings.seeds[0].url
    prompt = _build_prompt(raw_question, chunks, allowed_urls)

    try:
        draft = _call_groq(prompt, settings)
    except Exception as exc:
        # Safe fallback: return retrieved fact directly when available.
        if chunks:
            top = chunks[0]
            body = f"{top.text} (Source context: {top.section_label}.)"
            return _format_answer(body, top.source_url, settings)
        raise RuntimeError(f"Answer generation failed: {exc}") from exc

    # Remove any model-provided last-updated line; service appends it.
    draft = re.sub(r"Last updated from sources:.*$", "", draft, flags=re.IGNORECASE | re.MULTILINE).strip()
    # Remove source lines/URLs from body; we'll enforce citation separately.
    body = re.sub(r"(?im)^\s*Source\s*:\s*https?://\S+\s*$", "", draft).strip()
    body = re.sub(r"(?i)\bSource\s*:\s*https?://\S+", "", body).strip()
    body = _limit_sentences(body, max_sentences=3)

    citation = _pick_citation_from_text(draft, allowed_urls, fallback_citation)
    if citation not in allowed_urls:
        citation = fallback_citation

    # Numeric grounding guard: if answer includes numbers not present in chunks, use missing-fact template.
    if not _numbers_supported(body, chunks):
        return _template_missing_fact(settings, chunks)

    # If model claims not found, use deterministic missing-fact template with allowed citation.
    if "couldn’t find that exact fact" in body.lower() or "couldn't find that exact fact" in body.lower():
        return _template_missing_fact(settings, chunks)

    if not body:
        return _template_missing_fact(settings, chunks)

    return _format_answer(body, citation, settings)


def main() -> None:
    import sys

    question = " ".join(sys.argv[1:]).strip() or "What is the expense ratio of HDFC Large Cap Fund?"
    print(generate_answer(question))


if __name__ == "__main__":
    main()
