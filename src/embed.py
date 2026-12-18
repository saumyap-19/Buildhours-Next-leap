"""Phase 4: embed chunk text with the configured sentence-transformer model.

The same model and embedding function are used during ingestion and at query time.
Vectors are L2-normalized so cosine similarity works consistently in Chroma.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sentence_transformers import SentenceTransformer

from src.config import ROOT, Settings, load_config

_MODEL_CACHE: dict[str, SentenceTransformer] = {}


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def load_chunks(settings: Settings | None = None) -> list[dict[str, Any]]:
    settings = settings or load_config()
    path = settings.chunks_path
    if not path.is_file():
        raise FileNotFoundError(
            f"Chunks file not found: {_rel(path)}. Run `python -m src.chunk` first."
        )
    chunks: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON in {_rel(path)} line {line_no}: {exc}") from exc
            text = str(row.get("text") or "").strip()
            if not text:
                raise ValueError(f"Chunk at {_rel(path)} line {line_no} is missing text")
            chunks.append(row)
    if not chunks:
        raise ValueError(f"No chunks found in {_rel(path)}. Run `python -m src.chunk` first.")
    return chunks


def get_model(settings: Settings | None = None) -> SentenceTransformer:
    """Load and cache the configured embedding model."""
    settings = settings or load_config()
    name = settings.embedding_model
    model = _MODEL_CACHE.get(name)
    if model is None:
        model = SentenceTransformer(name)
        _MODEL_CACHE[name] = model
    return model


def embed_texts(
    texts: list[str],
    *,
    settings: Settings | None = None,
    model: SentenceTransformer | None = None,
    batch_size: int = 32,
) -> list[list[float]]:
    """Embed texts using the configured model. Returns L2-normalized vectors."""
    if not texts:
        return []
    settings = settings or load_config()
    model = model or get_model(settings)
    vectors = model.encode(
        texts,
        batch_size=batch_size,
        show_progress_bar=False,
        normalize_embeddings=True,
        convert_to_numpy=True,
    )
    return vectors.astype("float32").tolist()


def embed_chunks(settings: Settings | None = None) -> dict[str, Any]:
    """Embed all chunk texts and write embedding metadata artifact."""
    settings = settings or load_config()
    chunks = load_chunks(settings)
    texts = [str(chunk["text"]) for chunk in chunks]
    model = get_model(settings)
    vectors = embed_texts(texts, settings=settings, model=model)

    dimension = len(vectors[0]) if vectors else 0
    meta = {
        "embedding_model": settings.embedding_model,
        "dimension": dimension,
        "chunk_count": len(chunks),
        "normalized": True,
        "chunks_path": _rel(settings.chunks_path),
    }

    meta_path = settings.embeddings_meta_path
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        **meta,
        "meta_path": _rel(meta_path),
        "vectors": vectors,
        "chunks": chunks,
    }


def main() -> None:
    result = embed_chunks()
    print(f"Embedded {result['chunk_count']} chunks")
    print(f"Model: {result['embedding_model']}")
    print(f"Dimension: {result['dimension']}")
    print(f"Metadata: {result['meta_path']}")


if __name__ == "__main__":
    main()
