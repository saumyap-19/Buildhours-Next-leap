"""Phase 5: store chunk embeddings in a persistent ChromaDB collection.

Upserts each chunk by stable chunk_id so re-running ingestion does not grow the
collection.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chromadb

from src.config import ROOT, Settings, load_config
from src.embed import embed_chunks


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _batched(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def get_collection(settings: Settings | None = None):
    """Open/create the configured persistent Chroma collection."""
    settings = settings or load_config()
    settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(settings.chroma_persist_dir))
    return client.get_or_create_collection(
        name=settings.chroma_collection_name,
        metadata={"hnsw:space": "cosine"},
    )


def store_chunks(
    settings: Settings | None = None,
    *,
    embedded: dict[str, Any] | None = None,
    batch_size: int = 100,
) -> dict[str, Any]:
    """Upsert embedded chunks into Chroma. Returns a storage summary."""
    settings = settings or load_config()
    embedded = embedded or embed_chunks(settings)
    chunks: list[dict[str, Any]] = embedded["chunks"]
    vectors: list[list[float]] = embedded["vectors"]

    if len(chunks) != len(vectors):
        raise ValueError("Chunk count and embedding count do not match")

    collection = get_collection(settings)

    ids = [str(chunk["chunk_id"]) for chunk in chunks]
    documents = [str(chunk["text"]) for chunk in chunks]
    metadatas = [
        {
            "source_url": str(chunk["source_url"]),
            "scheme_name": str(chunk["scheme_name"]),
            "section_label": str(chunk["section_label"]),
        }
        for chunk in chunks
    ]

    for index_batch in _batched(list(range(len(ids))), batch_size):
        collection.upsert(
            ids=[ids[i] for i in index_batch],
            documents=[documents[i] for i in index_batch],
            embeddings=[vectors[i] for i in index_batch],
            metadatas=[metadatas[i] for i in index_batch],
        )

    # Remove stale rows from previous runs so the collection matches current chunks.
    existing = collection.get(include=[])
    existing_ids = set(existing.get("ids") or [])
    stale_ids = sorted(existing_ids - set(ids))
    if stale_ids:
        for stale_batch in _batched(stale_ids, batch_size):
            collection.delete(ids=stale_batch)

    count = collection.count()
    return {
        "collection_name": settings.chroma_collection_name,
        "persist_dir": _rel(settings.chroma_persist_dir),
        "chunk_count": len(chunks),
        "stored_count": count,
        "stale_removed": len(stale_ids),
        "embedding_model": settings.embedding_model,
        "dimension": embedded["dimension"],
    }


def main() -> None:
    result = store_chunks()
    print(f"Collection: {result['collection_name']}")
    print(f"Persist dir: {result['persist_dir']}")
    print(f"Chunks upserted: {result['chunk_count']}")
    print(f"Vectors stored: {result['stored_count']}")
    print(f"Stale rows removed: {result['stale_removed']}")


if __name__ == "__main__":
    main()
