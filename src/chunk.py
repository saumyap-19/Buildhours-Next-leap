"""Phase 3: split loaded page text into fact-aware chunks.

Reads `.txt` files produced by `src.load` and writes `artifacts/chunks/chunks.jsonl`.
Facts are split on known labels (one chunk per field). Remaining text is split on
headings, then paragraphs when a section is too long.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src.config import ROOT, Settings, load_config

FACT_LABELS = [
    "Expense Ratio",
    "Exit Load",
    "Minimum SIP",
    "Lock-in",
    "Riskometer",
    "Benchmark",
]

MAX_SECTION_CHARS = 800

# Lines that are definitions/UI chrome, not field values.
SKIP_VALUE_PREFIXES = (
    "a fee payable",
    "a percentage of your capital gains",
    "a form of tax",
    "exit load, stamp duty",
    "understand terms",
    "stamp duty on investment",
    "from july",
    "see all",
    "calculate",
)
SKIP_VALUE_EXACT = {
    "--", "exit load", "expense ratio", "minimum sip", "minimum investments",
    "min. for 1st investment", "min. for 2nd investment onwards",
    "fund benchmark", "scheme information document(sid)", "tax implication",
}



@dataclass
class Chunk:
    chunk_id: str
    text: str
    source_url: str
    scheme_name: str
    section_label: str


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _chunk_id(source_url: str, section_label: str, text: str) -> str:
    raw = f"{source_url}|{section_label}|{text}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _load_pages(settings: Settings) -> list[dict[str, Any]]:
    manifest_path = settings.loaded_dir / "manifest.json"
    pages: list[dict[str, Any]] = []
    if manifest_path.is_file():
        manifest = _read_json(manifest_path)
        for page in manifest.get("pages", []):
            if page.get("http_status") != 200 or page.get("error"):
                continue
            pages.append(
                {
                    "slug": page["slug"],
                    "scheme_name": page["scheme_name"],
                    "page_type": page.get("page_type", ""),
                    "source_url": page["url"],
                    "text_path": settings.root / page["text_path"],
                }
            )
    else:
        # Fall back to configured seeds when manifest is absent.
        for seed in settings.seeds:
            text_path = settings.loaded_dir / f"{seed.slug}.txt"
            if text_path.is_file():
                pages.append(
                    {
                        "slug": seed.slug,
                        "scheme_name": seed.scheme_name,
                        "page_type": seed.page_type,
                        "source_url": seed.url,
                        "text_path": text_path,
                    }
                )

    if not pages:
        raise FileNotFoundError(
            f"No loaded page text found in { _rel(settings.loaded_dir) }. Run `python -m src.load` first."
        )
    return pages


def _canonical_label(line: str) -> str | None:
    cleaned = line.strip().strip(":").strip()
    lower = cleaned.lower()
    if lower.startswith("expense ratio"):
        if "fee payable" in lower or "total percentage" in lower:
            return None
        return "Expense Ratio"
    if lower.startswith("exit load"):
        if "fee payable" in lower:
            return None
        return "Exit Load"
    if lower in {"min. sip amount", "min sip amount", "minimum sip", "minimum sip amount", "min. for 1st investment"}:
        return "Minimum SIP"
    if lower.startswith("minimum sip investment is set to"):
        return "Minimum SIP"
    if lower in {"lock-in", "lock in", "lockin"} or "lock-in" in lower:
        return "Lock-in"
    if "riskometer" in lower:
        return "Riskometer"
    if "is rated" in lower and "risk" in lower:
        return "Riskometer"
    if lower in {"fund benchmark", "benchmark"}:
        return "Benchmark"
    if ":" in line:
        left = line.split(":", 1)[0].strip().lower()
        if left in {"expense ratio", "exit load", "minimum sip", "min sip amount", "lock-in", "benchmark", "riskometer"}:
            return _canonical_label(left)
    return None


def _extract_label_value(line: str, label: str) -> str:
    """Return value from a same-line 'Label: value' form, else empty string."""
    stripped = line.strip()
    m = re.match(r"^Minimum SIP Investment is set to\s*(.+?)\s*$", stripped, flags=re.IGNORECASE)
    if label == "Minimum SIP" and m:
        return _normalize(m.group(1).rstrip("."))

    if label == "Lock-in":
        m = re.search(r"(\d+\s*(?:Y|Yr|Year|Years)[^A-Za-z0-9]*Lock[- ]?in)", stripped, flags=re.IGNORECASE)
        if m:
            return _normalize(m.group(1))
        m = re.search(r"(Lock[- ]?in\s*:?\s*\d+\s*(?:Y|Yr|Year|Years)[^.]*)", stripped, flags=re.IGNORECASE)
        if m:
            return _normalize(m.group(1).split(":", 1)[-1])
    if label == "Riskometer":
        m = re.search(r"(?:is rated|rated)\s+([A-Za-z ]+?Risk)\b", stripped, flags=re.IGNORECASE)
        if m:
            return _normalize(m.group(1).title().replace(" Risk", " Risk"))

    patterns = [
        rf"^\s*{re.escape(label)}\s*[:\-]\s*(.+?)\s*$",
    ]
    for pattern in patterns:
        match = re.match(pattern, stripped, flags=re.IGNORECASE)
        if match:
            return _normalize(match.group(1))
    if ":" in stripped:
        left, right = stripped.split(":", 1)
        if _canonical_label(left) == label and right.strip():
            return _normalize(right)
    return ""


def _is_bad_value(label: str, value: str) -> bool:
    if not value:
        return True
    norm = _normalize(value)
    lower = norm.lower()
    if lower in SKIP_VALUE_EXACT:
        return True
    if any(lower.startswith(p) for p in SKIP_VALUE_PREFIXES):
        return True
    # Generic definition-like text is not a usable fact value.
    if label in {"Expense Ratio", "Exit Load"} and len(norm) > 120 and norm.endswith("."):
        return True
    return False


def _looks_like_boundary(line: str, current_label: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    label = _canonical_label(stripped)
    if label and label != current_label:
        return True
    key = _norm_key(stripped)
    if key in {
        "nav", "aum", "fund size", "age", "holder", "exit load about", "recent",
        "view all", "calculate", "invest now", "add to watchlist", "rating",
        "return calculator", "fund details", "overview", "scheme details",
        "minimum investments", "min for 1st investment", "min for 2nd investment onwards",
        "min for 1st investment", "stamp duty on investment", "tax implication",
        "tax", "stamp duty", "understand terms", "expense ratio", "exit load",
    }:
        return True
    return False


def extract_fact_chunks(text: str, *, source_url: str, scheme_name: str) -> tuple[list[Chunk], set[int]]:
    lines = [line.strip() for line in text.splitlines()]
    consumed: set[int] = set()
    chunks: list[Chunk] = []
    seen_labels: set[str] = set()

    def next_nonempty(start_idx: int, max_lookahead: int = 6) -> tuple[int | None, str | None]:
        seen = 0
        j = start_idx
        while j < len(lines) and seen < max_lookahead:
            candidate = lines[j].strip()
            j += 1
            if not candidate:
                continue
            seen += 1
            return j - 1, candidate
        return None, None

    i = 0
    while i < len(lines):
        line = lines[i]
        label = _canonical_label(line)
        if not label or label in seen_labels:
            i += 1
            continue

        value = _extract_label_value(line, label)
        start = i
        j = i + 1

        if not value:
            idx, candidate = next_nonempty(i + 1, max_lookahead=6)
            if candidate:
                if _canonical_label(candidate) and _canonical_label(candidate) != label:
                    candidate = None
                elif _looks_like_heading(candidate) and label not in {"Expense Ratio", "Exit Load", "Benchmark"}:
                    candidate = None
                elif _is_bad_value(label, candidate):
                    if label == "Exit Load":
                        scan = i + 1
                        picked = None
                        picked_idx = None
                        seen = 0
                        while scan < len(lines) and seen < 10:
                            cand = lines[scan].strip(); scan += 1
                            if not cand:
                                continue
                            seen += 1
                            if _canonical_label(cand) and _canonical_label(cand) != label:
                                break
                            low = cand.lower()
                            if low.startswith("exit load of") or low == "nil" or ("if redeemed" in low and "exit" in low):
                                picked = cand; picked_idx = scan - 1; break
                        if picked:
                            candidate = picked; idx = picked_idx
                        elif candidate.lower() == "nil":
                            candidate = "Nil"
                        else:
                            candidate = None
                    else:
                        candidate = None
                if candidate and not _is_bad_value(label, candidate):
                    value = _normalize(candidate)
                    j = (idx or i) + 1

        if not value:
            # Fallback: collect short lines until next label/boundary.
            value_lines: list[str] = []
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt:
                    if value_lines and (j + 1 >= len(lines) or not lines[j + 1].strip()):
                        j += 1
                        break
                    j += 1
                    continue
                if _canonical_label(nxt) and _canonical_label(nxt) != label:
                    break
                if _looks_like_boundary(nxt, label):
                    break
                if _looks_like_heading(nxt) and value_lines:
                    break
                if not _is_bad_value(label, nxt):
                    value_lines.append(nxt)
                j += 1
                if len(" ".join(value_lines)) > 220:
                    break
            value = _normalize(" ".join(value_lines))

        if value and not _is_bad_value(label, value):
            seen_labels.add(label)
            text_value = f"{label}: {value}"
            chunks.append(
                Chunk(
                    chunk_id=_chunk_id(source_url, label, text_value),
                    text=text_value,
                    source_url=source_url,
                    scheme_name=scheme_name,
                    section_label=label,
                )
            )
            for k in range(start, max(j, start + 1)):
                consumed.add(k)
            i = j
        else:
            i = start + 1

    return chunks, consumed


def _looks_like_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _canonical_label(stripped):
        return False
    if len(stripped) > 90:
        return False
    if stripped.endswith((".", "!", "?", "%")):
        return False
    words = stripped.split()
    if len(words) > 12:
        return False
    known = {
        "Fund Details", "Overview", "Scheme Details", "Top Holdings", "Fund Manager",
        "Investment Objective", "Minimum investments", "About this fund",
        "Exit load, stamp duty and tax", "Tax implication", "Returns and performance",
        "Understand terms",
    }
    if stripped in known:
        return True
    if stripped.startswith("About "):
        return True
    alpha = [w for w in words if re.search(r"[A-Za-z]", w)]
    if alpha and all(w[:1].isupper() for w in alpha if w[:1].isalpha()):
        lowered = stripped.lower()
        if lowered.startswith(("invest in", "the ", "this ", "as of", "for ", "a fee", "a percentage", "a form")):
            return False
        return len(words) <= 8
    return False


def _split_long_text(text: str, max_chars: int = MAX_SECTION_CHARS) -> list[str]:
    normalized = _normalize(text)
    if len(normalized) <= max_chars:
        return [normalized] if normalized else []

    # Split on paragraph/sentence-like boundaries while keeping chunks readable.
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", normalized)
    if len(parts) == 1:
        parts = normalized.split(". ")
        parts = [p + ("." if not p.endswith(".") else "") for p in parts if p]

    pieces: list[str] = []
    current = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        candidate = f"{current} {part}".strip() if current else part
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
            # Hard-wrap a very long single part.
            while len(part) > max_chars:
                cut = part.rfind(" ", 0, max_chars)
                cut = cut if cut > 100 else max_chars
                pieces.append(part[:cut].strip())
                part = part[cut:].strip()
            current = part
    if current:
        pieces.append(current)
    return [p for p in pieces if p]


def extract_section_chunks(
    text: str,
    *,
    source_url: str,
    scheme_name: str,
    consumed: set[int],
) -> list[Chunk]:
    lines = [line.strip() for line in text.splitlines()]
    sections: list[tuple[str, list[str]]] = []
    current_heading = "Overview"
    current_lines: list[str] = []

    for idx, line in enumerate(lines):
        if idx in consumed or not line:
            if not line and current_lines and current_lines[-1] != "":
                current_lines.append("")
            continue
        # Don't emit raw fact-label lines as prose; they are handled as facts or ignored.
        if _canonical_label(line):
            continue
        if _looks_like_heading(line) and (not current_lines or len(" ".join(current_lines)) < 120 or line != current_heading):
            section_text = "\n".join(current_lines).strip()
            if section_text:
                sections.append((current_heading, [p for p in section_text.split("\n") if p is not None]))
            current_heading = line.strip()
            current_lines = []
            continue
        current_lines.append(line)

    section_text = "\n".join(current_lines).strip()
    if section_text:
        sections.append((current_heading, [p for p in section_text.split("\n") if p is not None]))

    chunks: list[Chunk] = []
    seen: set[str] = set()
    for heading, raw_lines in sections:
        paragraph_text = " ".join(_normalize(x) for x in raw_lines if _normalize(x))
        paragraph_text = _normalize(paragraph_text)
        if not paragraph_text or len(paragraph_text) < 40:
            continue
        # Skip obvious nav/footer boilerplate.
        lower = paragraph_text.lower()
        if lower.startswith("copyright") or lower.startswith("version "):
            continue
        if _norm_key(paragraph_text) in {_norm_key(lbl) for lbl in FACT_LABELS}:
            continue
        for piece in _split_long_text(paragraph_text, MAX_SECTION_CHARS):
            if _norm_key(piece) in seen:
                continue
            seen.add(_norm_key(piece))
            section_label = heading if heading else "Overview"
            chunks.append(
                Chunk(
                    chunk_id=_chunk_id(source_url, section_label, piece),
                    text=piece,
                    source_url=source_url,
                    scheme_name=scheme_name,
                    section_label=section_label,
                )
            )
    return chunks


def chunk_page(text: str, *, source_url: str, scheme_name: str, page_type: str = "") -> list[Chunk]:
    # Scheme pages have labeled facts; AMC overview page is section-chunked only.
    if page_type == "scheme":
        fact_chunks, consumed = extract_fact_chunks(text, source_url=source_url, scheme_name=scheme_name)
    else:
        fact_chunks, consumed = [], set()

    section_chunks = extract_section_chunks(text, source_url=source_url, scheme_name=scheme_name, consumed=consumed)

    chunks: list[Chunk] = []
    seen_ids: set[str] = set()
    for chunk in [*fact_chunks, *section_chunks]:
        if chunk.chunk_id in seen_ids:
            continue
        seen_ids.add(chunk.chunk_id)
        chunks.append(chunk)
    return chunks


def build_chunks(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or load_config()
    pages = _load_pages(settings)

    all_chunks: list[Chunk] = []
    per_page: list[dict[str, Any]] = []
    for page in pages:
        text = page["text_path"].read_text(encoding="utf-8")
        chunks = chunk_page(
            text,
            source_url=page["source_url"],
            scheme_name=page["scheme_name"],
            page_type=page.get("page_type", ""),
        )
        all_chunks.extend(chunks)
        per_page.append(
            {
                "slug": page["slug"],
                "source_url": page["source_url"],
                "scheme_name": page["scheme_name"],
                "chunk_count": len(chunks),
            }
        )

    settings.chunks_path.parent.mkdir(parents=True, exist_ok=True)
    with settings.chunks_path.open("w", encoding="utf-8") as handle:
        for chunk in all_chunks:
            handle.write(json.dumps(asdict(chunk), ensure_ascii=False) + "\n")

    return {
        "chunks_path": _rel(settings.chunks_path),
        "page_count": len(pages),
        "chunk_count": len(all_chunks),
        "pages": per_page,
    }


def main() -> None:
    result = build_chunks()
    print(f"Wrote {result['chunk_count']} chunks from {result['page_count']} pages")
    print(f"Chunks: {result['chunks_path']}")
    for page in result["pages"]:
        print(f"- {page['slug']}: {page['chunk_count']}")


if __name__ == "__main__":
    main()
