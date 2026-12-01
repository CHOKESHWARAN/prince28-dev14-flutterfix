"""Integration tests for embedding_cache and Chunk.embedding persistence against PostgreSQL."""

from sqlalchemy import func, select

from flutterfix.db.chunks import (
    count_cached_vectors,
    count_chunk_embedding_stats,
    get_cached_embeddings,
    save_cached_embeddings,
)
from flutterfix.db.models import Chunk, Document, EmbeddingCache, Page
from flutterfix.rag.chunk import compute_chunk_hash
from flutterfix.rag.embed import FakeEmbedder, embed_chunks


async def test_embedding_cache_uniqueness_restoration_and_idempotency(db_session):
    """Verify cache composite PK, model/dim isolation, restoration, and repeat idempotency."""
    doc = Document(
        external_id="int-embed-001",
        title="Embed Integration Doc",
        sha256="docsha123",
    )
    page = Page(page_no=1, text="Flutter Widget lifecycle overview.")
    doc.pages.append(page)
    c1_text = "Flutter StatelessWidget is immutable."
    c2_text = "Flutter StatefulWidget maintains mutable state."
    c3_text = "Flutter StatelessWidget is immutable."  # intentional duplicate text
    c1 = Chunk(
        chunk_index=0,
        page_no=1,
        strategy="structure",
        text=c1_text,
        headings=["Widgets"],
        token_count=5,
        sha256=compute_chunk_hash(c1_text),
    )
    c2 = Chunk(
        chunk_index=1,
        page_no=1,
        strategy="structure",
        text=c2_text,
        headings=["Widgets"],
        token_count=6,
        sha256=compute_chunk_hash(c2_text),
    )
    c3 = Chunk(
        chunk_index=2,
        page_no=1,
        strategy="structure",
        text=c3_text,
        headings=["Widgets"],
        token_count=5,
        sha256=compute_chunk_hash(c3_text),
    )
    doc.chunks.extend([c1, c2, c3])
    db_session.add(doc)
    await db_session.commit()

    embedder = FakeEmbedder(model="gemini-embedding-001", dims=768, batch_size=16)

    # 1. First embed run populates embedding_cache and updates all 3 chunks
    stats1 = await embed_chunks(db_session, embedder, batch_size=16, document_id=doc.id)
    assert stats1.embedded == 3
    assert stats1.remaining == 0
    assert stats1.api_requests == 1
    assert await count_cached_vectors(db_session, model="gemini-embedding-001", dims=768) == 2

    # 2. Composite PK isolates same sha256 under another model or dimension
    alt_vec_256 = [0.1] * 256
    await save_cached_embeddings(
        db_session,
        [(c1.sha256, alt_vec_256)],
        model="gemini-embedding-001",
        dims=256,
    )
    await save_cached_embeddings(
        db_session,
        [(c1.sha256, [0.2] * 768)],
        model="gemini-embedding-2",
        dims=768,
    )
    # Duplicate insert with same composite key must be ignored idempotently
    await save_cached_embeddings(
        db_session,
        [(c1.sha256, alt_vec_256)],
        model="gemini-embedding-001",
        dims=256,
    )
    await db_session.commit()

    total_cache_rows = await db_session.scalar(select(func.count()).select_from(EmbeddingCache))
    assert total_cache_rows == 4

    # Lookup returns exact model+dims vector
    cached_256 = await get_cached_embeddings(
        db_session, [c1.sha256], model="gemini-embedding-001", dims=256
    )
    assert len(cached_256[c1.sha256]) == 256

    # 3. Repeat run with already-embedded chunks issues zero API calls
    stats2 = await embed_chunks(db_session, embedder, batch_size=16, document_id=doc.id)
    assert stats2.embedded == 0
    assert stats2.api_requests == 0
    assert stats2.remaining == 0

    # 4. Nulling Chunk.embedding restores from cache with zero API requests
    c1.embedding = None
    c2.embedding = None
    await db_session.commit()
    pre = await count_chunk_embedding_stats(db_session, document_id=doc.id)
    assert pre["missing"] == 2

    stats3 = await embed_chunks(db_session, embedder, batch_size=16, document_id=doc.id)
    assert stats3.embedded == 2
    assert stats3.cache_hits == 2
    assert stats3.cache_misses == 0
    assert stats3.api_requests == 0
    assert stats3.remaining == 0
