"""Database repository helpers for chunks and embedding cache."""

from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from flutterfix.db.models import Chunk, EmbeddingCache
from flutterfix.rag.chunk import compute_chunk_hash


async def get_missing_embedding_chunks(
    session: AsyncSession,
    *,
    limit: int | None = None,
    strategy: str | None = None,
    document_id: int | None = None,
    after_id: int = 0,
) -> list[Chunk]:
    """Retrieve persisted chunks whose embedding vector is NULL, in bounded batches."""
    stmt = select(Chunk).where(Chunk.embedding.is_(None), Chunk.id > after_id)
    if strategy:
        stmt = stmt.where(Chunk.strategy == strategy)
    if document_id is not None:
        stmt = stmt.where(Chunk.document_id == document_id)
    stmt = stmt.order_by(Chunk.id.asc())
    if limit is not None and limit > 0:
        stmt = stmt.limit(limit)
    return list((await session.scalars(stmt)).all())


async def get_cached_embeddings(
    session: AsyncSession,
    sha256_list: Sequence[str],
    model: str,
    dims: int,
) -> dict[str, list[float]]:
    """Look up cached embedding vectors keyed by (sha256, model, dims)."""
    unique_hashes = list(dict.fromkeys(h for h in sha256_list if h))
    if not unique_hashes:
        return {}

    stmt = select(EmbeddingCache).where(
        EmbeddingCache.sha256.in_(unique_hashes),
        EmbeddingCache.model == model,
        EmbeddingCache.dims == dims,
    )
    rows = (await session.scalars(stmt)).all()
    return {row.sha256: [float(x) for x in row.vector] for row in rows}


async def save_cached_embeddings(
    session: AsyncSession,
    entries: Sequence[tuple[str, Sequence[float]]],
    model: str,
    dims: int,
) -> int:
    """Idempotently store embedding vectors in embedding_cache without duplicates."""
    seen: set[str] = set()
    rows: list[dict[str, object]] = []
    for sha256, vec in entries:
        if not sha256 or sha256 in seen:
            continue
        if len(vec) != dims:
            raise ValueError(f"Expected {dims} dimensions for cache entry, got {len(vec)}")
        seen.add(sha256)
        rows.append(
            {
                "sha256": sha256,
                "model": model,
                "dims": dims,
                "vector": [float(x) for x in vec],
            }
        )

    if not rows:
        return 0

    stmt = (
        insert(EmbeddingCache)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["sha256", "model", "dims"])
    )
    await session.execute(stmt)
    return len(rows)


async def update_chunk_embeddings(
    session: AsyncSession,
    updates: Sequence[tuple[int, Sequence[float]]],
    *,
    expected_dims: int = 768,
) -> int:
    """Persist normalized vectors onto Chunk.embedding rows."""
    updated = 0
    for chunk_id, vec in updates:
        if len(vec) != expected_dims:
            raise ValueError(f"Chunk.embedding requires {expected_dims} dimensions, got {len(vec)}")
        await session.execute(
            update(Chunk).where(Chunk.id == chunk_id).values(embedding=[float(x) for x in vec])
        )
        updated += 1
    return updated


async def count_chunk_embedding_stats(
    session: AsyncSession,
    *,
    strategy: str | None = None,
    document_id: int | None = None,
) -> dict[str, int]:
    """Return total, embedded, and missing chunk counts without loading vectors."""
    base = select(func.count(Chunk.id))
    embedded_stmt = select(func.count(Chunk.id)).where(Chunk.embedding.is_not(None))
    if strategy:
        base = base.where(Chunk.strategy == strategy)
        embedded_stmt = embedded_stmt.where(Chunk.strategy == strategy)
    if document_id is not None:
        base = base.where(Chunk.document_id == document_id)
        embedded_stmt = embedded_stmt.where(Chunk.document_id == document_id)

    total = int((await session.scalar(base)) or 0)
    embedded = int((await session.scalar(embedded_stmt)) or 0)

    return {
        "total": total,
        "embedded": embedded,
        "missing": max(0, total - embedded),
    }


async def count_cached_vectors(
    session: AsyncSession,
    *,
    model: str | None = None,
    dims: int | None = None,
) -> int:
    """Count rows currently stored in embedding_cache."""
    stmt = select(func.count(EmbeddingCache.sha256))
    if model:
        stmt = stmt.where(EmbeddingCache.model == model)
    if dims is not None:
        stmt = stmt.where(EmbeddingCache.dims == dims)
    return int((await session.scalar(stmt)) or 0)


async def ensure_chunk_sha256(chunk: Chunk) -> str:
    """Return existing D11 chunk sha256 or compute it deterministically from chunk text."""
    if chunk.sha256:
        return chunk.sha256
    chunk.sha256 = compute_chunk_hash(chunk.text)
    return chunk.sha256
