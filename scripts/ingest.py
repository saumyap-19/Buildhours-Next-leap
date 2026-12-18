"""Run the ingestion pipeline: load -> chunk -> embed -> store.

Usage:
    python scripts/ingest.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.chunk import build_chunks
from src.load import load_corpus
from src.store import store_chunks


def main() -> None:
    manifest = load_corpus()
    print(f"Pages loaded: {manifest['loaded_count']}/{manifest['seed_count']}")

    chunks = build_chunks()
    print(f"Chunks written: {chunks['chunk_count']}")

    stored = store_chunks()
    print(f"Vectors stored: {stored['stored_count']}")
    print(f"Chroma collection: {stored['collection_name']} ({stored['persist_dir']})")
    print(f"Last updated from sources: {manifest['last_updated_from_sources']}")


if __name__ == "__main__":
    main()
