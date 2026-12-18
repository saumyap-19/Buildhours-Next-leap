"""Load non-secret settings and environment variables for the FAQ assistant."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "settings.yaml"


@dataclass(frozen=True)
class SeedPage:
    slug: str
    scheme_name: str
    page_type: str
    url: str


@dataclass(frozen=True)
class OfficialLink:
    url: str
    type: str
    used_for: str
    scheme_name: str


@dataclass(frozen=True)
class Settings:
    root: Path
    corpus_name: str
    seeds: tuple[SeedPage, ...]
    embedding_model: str
    chroma_persist_dir: Path
    chroma_collection_name: str
    top_k: int
    loaded_dir: Path
    chunks_path: Path
    embeddings_meta_path: Path
    official_links: tuple[OfficialLink, ...]
    chat_provider: str
    chat_model: str


def load_config() -> Settings:
    load_dotenv(ROOT / ".env")
    if not CONFIG_PATH.is_file():
        raise FileNotFoundError(f"Missing config file: {CONFIG_PATH}")

    with CONFIG_PATH.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}

    seeds = _seeds(raw.get("seeds"))
    embedding_model = str((raw.get("embedding") or {}).get("model") or "").strip()
    if not embedding_model:
        raise ValueError("embedding.model is missing in config/settings.yaml")

    chroma = raw.get("chroma") or {}
    persist_dir = str(chroma.get("persist_dir") or "").strip()
    collection_name = str(chroma.get("collection_name") or "").strip()
    if not persist_dir or not collection_name:
        raise ValueError("chroma.persist_dir and chroma.collection_name are required")

    paths = raw.get("paths") or {}
    retrieval = raw.get("retrieval") or {}

    return Settings(
        root=ROOT,
        corpus_name=str(raw.get("corpus_name") or "hdfc_groww_v1"),
        seeds=seeds,
        embedding_model=embedding_model,
        chroma_persist_dir=_under_root(persist_dir),
        chroma_collection_name=collection_name,
        top_k=int(retrieval.get("top_k") or 4),
        loaded_dir=_under_root(str(paths.get("loaded_dir") or "artifacts/loaded")),
        chunks_path=_under_root(str(paths.get("chunks_path") or "artifacts/chunks/chunks.jsonl")),
        embeddings_meta_path=_under_root(
            str(paths.get("embeddings_meta_path") or "artifacts/embeddings/embeddings.meta.json")
        ),
        official_links=_official_links(raw.get("official_links") or []),
        chat_provider=os.getenv("CHAT_PROVIDER", "groq").strip() or "groq",
        chat_model=os.getenv("CHAT_MODEL", "").strip(),
    )


def _seeds(value: object) -> tuple[SeedPage, ...]:
    if not isinstance(value, list) or len(value) != 5:
        raise ValueError("config must list exactly 5 seed URLs")

    pages: list[SeedPage] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each seed must be a mapping with slug, scheme_name, page_type, and url")
        url = str(item.get("url") or "").strip()
        slug = str(item.get("slug") or "").strip()
        scheme_name = str(item.get("scheme_name") or "").strip()
        page_type = str(item.get("page_type") or "").strip()
        if not url or not slug or not scheme_name or not page_type:
            raise ValueError(f"seed is missing slug, scheme_name, page_type, or url: {item}")
        if not url.startswith("https://groww.in/"):
            raise ValueError(f"seed URL must be a Groww https URL: {url}")
        pages.append(SeedPage(slug=slug, scheme_name=scheme_name, page_type=page_type, url=url))
    return tuple(pages)


def _official_links(value: object) -> tuple[OfficialLink, ...]:
    if not isinstance(value, list):
        raise ValueError("official_links must be a list")
    links: list[OfficialLink] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each official link must be a mapping")
        url = str(item.get("url") or "").strip()
        link_type = str(item.get("type") or "").strip()
        used_for = str(item.get("used_for") or "").strip()
        if not url.startswith("https://") or not link_type or not used_for:
            raise ValueError(f"official link needs an https url, type, and used_for: {item}")
        links.append(
            OfficialLink(
                url=url,
                type=link_type,
                used_for=used_for,
                scheme_name=str(item.get("scheme_name") or ""),
            )
        )
    return tuple(links)


def _under_root(relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute():
        return path
    return ROOT / path
