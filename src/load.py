"""Phase 2: scrape the configured seed pages into artifacts/loaded/.

Fetches only the five configured seed URLs. For each page it writes the raw HTML,
visible text, and per-page metadata. A manifest records the run and the
`last_updated_from_sources` UTC date used by answers.

If any page is not HTTP 200 (or cannot be fetched), the error is recorded in the
manifest and the loader stops without producing a partial corpus.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

from src.config import ROOT, SeedPage, Settings, load_config

USER_AGENT = "hdfc-faq-assistant/0.1 (+https://groww.in; facts-only prototype)"


@dataclass
class PageRecord:
    slug: str
    scheme_name: str
    page_type: str
    url: str
    title: str
    fetched_at: str
    http_status: int | None
    content_type: str
    html_path: str | None
    text_path: str | None
    meta_path: str | None
    error: str | None = None


def extract_visible_text(html: str) -> str:
    """Return visible page text while preserving fact labels and values."""
    soup = BeautifulSoup(html, "lxml")

    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()

    root = soup.body or soup
    lines: list[str] = []
    for raw_line in root.get_text(separator="\n", strip=True).splitlines():
        line = " ".join(raw_line.split())
        if line:
            lines.append(line)
    return "\n".join(lines).strip() + ("\n" if lines else "")


def extract_title(html: str, fallback: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    if soup.title and soup.title.get_text(strip=True):
        return " ".join(soup.title.get_text(" ", strip=True).split())
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_title and og_title.get("content"):
        return " ".join(str(og_title["content"]).split())
    return fallback


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _manifest(
    *,
    settings: Settings,
    started_at: datetime,
    pages: list[PageRecord],
    errors: list[dict[str, str]],
    status: str,
) -> dict[str, Any]:
    return {
        "corpus_name": settings.corpus_name,
        "status": status,
        "started_at": started_at.isoformat(),
        "last_updated_from_sources": started_at.date().isoformat(),
        "seed_count": len(settings.seeds),
        "loaded_count": sum(1 for page in pages if page.http_status == 200 and not page.error),
        "pages": [asdict(page) for page in pages],
        "errors": errors,
    }


def _fetch_page(client: httpx.Client, seed: SeedPage, output_dir: Path, fetched_at: str) -> PageRecord:
    response = client.get(seed.url, follow_redirects=True)
    content_type = response.headers.get("content-type", "")
    html_path = output_dir / f"{seed.slug}.html"
    text_path = output_dir / f"{seed.slug}.txt"
    meta_path = output_dir / f"{seed.slug}.meta.json"

    title = extract_title(response.text, seed.scheme_name)
    record = PageRecord(
        slug=seed.slug,
        scheme_name=seed.scheme_name,
        page_type=seed.page_type,
        url=seed.url,
        title=title,
        fetched_at=fetched_at,
        http_status=response.status_code,
        content_type=content_type,
        html_path=_rel(html_path),
        text_path=_rel(text_path),
        meta_path=_rel(meta_path),
    )

    html_path.write_text(response.text, encoding="utf-8")
    text = extract_visible_text(response.text)
    text_path.write_text(text, encoding="utf-8")

    meta = asdict(record)
    meta["text_characters"] = len(text)
    _write_json(meta_path, meta)

    if response.status_code != 200:
        record.error = f"Expected HTTP 200 but got {response.status_code}"
    return record


def load_corpus(settings: Settings | None = None) -> dict[str, Any]:
    """Fetch all configured seed pages and write the loaded-corpus manifest."""
    settings = settings or load_config()
    output_dir = settings.loaded_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    started_at = _utc_now()
    fetched_at = started_at.isoformat()
    pages: list[PageRecord] = []
    errors: list[dict[str, str]] = []

    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
    with httpx.Client(headers=headers, timeout=30.0, follow_redirects=True) as client:
        for seed in settings.seeds:
            try:
                record = _fetch_page(client, seed, output_dir, fetched_at)
                pages.append(record)
                if record.error:
                    errors.append({"url": seed.url, "slug": seed.slug, "error": record.error})
                    break
            except Exception as exc:  # pragma: no cover - network/runtime failures
                error = f"{type(exc).__name__}: {exc}"
                record = PageRecord(
                    slug=seed.slug,
                    scheme_name=seed.scheme_name,
                    page_type=seed.page_type,
                    url=seed.url,
                    title=seed.scheme_name,
                    fetched_at=fetched_at,
                    http_status=None,
                    content_type="",
                    html_path=None,
                    text_path=None,
                    meta_path=None,
                    error=error,
                )
                pages.append(record)
                errors.append({"url": seed.url, "slug": seed.slug, "error": error})
                meta_path = output_dir / f"{seed.slug}.meta.json"
                _write_json(meta_path, asdict(record))
                break

    status = "ok" if not errors and len(pages) == len(settings.seeds) else "failed"
    manifest = _manifest(
        settings=settings,
        started_at=started_at,
        pages=pages,
        errors=errors,
        status=status,
    )
    _write_json(output_dir / "manifest.json", manifest)

    if errors:
        details = "; ".join(f"{item['slug']}: {item['error']}" for item in errors)
        raise RuntimeError(
            "Seed page fetch failed; corpus is incomplete. "
            f"See { _rel(output_dir / 'manifest.json') } for details. {details}"
        )

    return manifest


def main() -> None:
    manifest = load_corpus()
    print(f"Loaded {manifest['loaded_count']}/{manifest['seed_count']} pages")
    print(f"Manifest: {_rel(load_config().loaded_dir / 'manifest.json')}")
    print(f"Last updated from sources: {manifest['last_updated_from_sources']}")


if __name__ == "__main__":
    main()
