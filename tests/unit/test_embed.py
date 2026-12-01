"""Unit tests for embeddings, vector cache, pacing, retries, and retrieval evaluation."""

import json
import math
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from flutterfix.config import Settings
from flutterfix.db.models import Chunk
from flutterfix.rag.chunk import compute_chunk_hash
from flutterfix.rag.embed import (
    ApiEmbedder,
    EmbeddingError,
    FakeEmbedder,
    LocalEmbedder,
    TokenBucketPacer,
    cosine_similarity,
    embed_chunks,
    normalize_vector,
)
from flutterfix.rag.eval import (
    IndexedChunk,
    compute_hit_at_k,
    compute_reciprocal_rank,
    evaluate_retrieval,
    load_retrieval_set,
    retrieve_top_k,
)


def _mock_unit_vector(dims: int, value: float = 1.0) -> list[float]:
    vec = [0.0] * dims
    vec[0] = value
    return vec


def test_settings_embed_api_key_fallback():
    s = Settings(app_env="ci", gemini_api_key="gm-secret-placeholder", _env_file=None)
    assert s.embed_api_key == "gm-secret-placeholder"
    assert s.embed_model == "gemini-embedding-001"
    assert s.embed_dims == 768
    assert s.embed_batch == 16
    assert s.embed_tpm == 25000

    s2 = Settings(
        app_env="ci",
        gemini_api_key="gm-key",
        embed_api_key="explicit-embed-key",
        _env_file=None,
    )
    assert s2.embed_api_key == "explicit-embed-key"


async def test_fake_embedder_deterministic():
    embedder = FakeEmbedder(model="fake-v1", dims=768)
    v1 = await embedder.embed_one("Flutter StatelessWidget overview")
    v2 = await embedder.embed_one("Flutter StatelessWidget overview")
    v3 = await embedder.embed_one("Different text about PopScope")

    assert len(v1) == 768
    assert v1 == v2
    assert v1 != v3
    assert math.isclose(math.sqrt(math.fsum(x * x for x in v1)), 1.0, rel_tol=1e-6)


def test_vector_normalization_and_zero_vector():
    normed = normalize_vector([3.0, 4.0])
    assert math.isclose(normed[0], 0.6, rel_tol=1e-6)
    assert math.isclose(normed[1], 0.8, rel_tol=1e-6)

    zeros = normalize_vector([0.0, 0.0, 0.0])
    assert zeros == [0.0, 0.0, 0.0]

    with pytest.raises(ValueError, match="empty"):
        normalize_vector([])


def test_cosine_similarity_and_dimension_mismatch():
    assert math.isclose(cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0, rel_tol=1e-6)
    assert math.isclose(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, abs_tol=1e-6)
    assert math.isclose(cosine_similarity([1.0, 0.0], [-1.0, 0.0]), -1.0, rel_tol=1e-6)
    assert cosine_similarity([0.0, 0.0], [1.0, 2.0]) == 0.0

    with pytest.raises(ValueError, match="Dimension mismatch"):
        cosine_similarity([1.0, 0.0], [1.0, 0.0, 0.0])


async def test_api_embedder_retry_on_5xx_and_429_with_retry_after():
    attempts = 0
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, text="rate limited")
        if attempts == 2:
            return httpx.Response(503, text="upstream overloaded")
        body = json.loads(request.content)
        assert body["model"] == "gemini-embedding-001"
        assert body["dimensions"] == 768
        vecs = [
            {"index": i, "embedding": _mock_unit_vector(768)} for i in range(len(body["input"]))
        ]
        return httpx.Response(200, json={"data": vecs})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    embedder = ApiEmbedder(
        api_key="test-key",
        model="gemini-embedding-001",
        dims=768,
        max_attempts=3,
        client=client,
        sleep=fake_sleep,
        tpm=100_000,
    )
    vecs = await embedder.embed_batch(["hello", "world"])
    await client.aclose()

    assert attempts == 3
    assert len(vecs) == 2
    assert len(vecs[0]) == 768
    assert slept[0] >= 2.0
    assert len(slept) == 2


async def test_api_embedder_dimension_mismatch_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    embedder = ApiEmbedder(
        api_key="test-key",
        model="gemini-embedding-001",
        dims=768,
        client=client,
        tpm=100_000,
    )
    with pytest.raises(EmbeddingError, match="dimension mismatch"):
        await embedder.embed_one("test text")
    await client.aclose()


async def test_local_embedder_mock_and_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "nomic-embed-text"
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0, 0.0, 0.0]}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    local = LocalEmbedder(model="nomic-embed-text", dims=4, client=client)
    vec = await local.embed_one("local embedding check")
    await client.aclose()
    assert len(vec) == 4
    assert math.isclose(vec[0], 0.6, rel_tol=1e-6)

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    fail_client = httpx.AsyncClient(transport=httpx.MockTransport(fail_handler))
    local_down = LocalEmbedder(
        model="nomic-embed-text",
        dims=4,
        client=fail_client,
        max_attempts=1,
    )
    with pytest.raises(EmbeddingError, match="unavailable|connection error"):
        await local_down.embed_one("hello")
    await fail_client.aclose()


async def test_token_pacer_sleeps_when_budget_exhausted():
    now = 0.0
    slept: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        slept.append(seconds)
        now += seconds

    # 600 TPM = 10 tokens/sec
    pacer = TokenBucketPacer(tpm=600, clock=fake_clock, sleep=fake_sleep)
    w1 = await pacer.acquire(500)
    w2 = await pacer.acquire(200)  # deficit = 100 tokens -> 10 seconds

    assert w1 == 0.0
    assert math.isclose(w2, 10.0, rel_tol=1e-6)
    assert slept == [10.0]


class _InMemoryChunkStore:
    """In-memory mock DB layer to test embed_chunks caching, batching, failure, and resume."""

    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self.cache: dict[tuple[str, str, int], list[float]] = {}

    async def get_missing(
        self, _session, *, limit=None, strategy=None, document_id=None, after_id=0
    ):
        rows = [
            c
            for c in self.chunks
            if c.embedding is None
            and c.id > after_id
            and (strategy is None or c.strategy == strategy)
            and (document_id is None or c.document_id == document_id)
        ]
        rows.sort(key=lambda c: c.id)
        return rows[:limit] if limit else rows

    async def get_cache(self, _session, sha256_list, model, dims):
        return {
            sha: list(self.cache[(sha, model, dims)])
            for sha in sha256_list
            if (sha, model, dims) in self.cache
        }

    async def save_cache(self, _session, entries, model, dims):
        count = 0
        for sha, vec in entries:
            key = (sha, model, dims)
            if key not in self.cache:
                self.cache[key] = list(vec)
                count += 1
        return count

    async def update_chunks(self, _session, updates, *, expected_dims=768):
        by_id = {c.id: c for c in self.chunks}
        for cid, vec in updates:
            assert len(vec) == expected_dims
            by_id[cid].embedding = list(vec)
        return len(updates)

    async def count_stats(self, _session, *, strategy=None, document_id=None):
        rows = [
            c
            for c in self.chunks
            if (strategy is None or c.strategy == strategy)
            and (document_id is None or c.document_id == document_id)
        ]
        emb = sum(1 for c in rows if c.embedding is not None)
        return {"total": len(rows), "embedded": emb, "missing": len(rows) - emb}

    async def count_cache(self, _session, *, model=None, dims=None):
        return sum(
            1
            for (_sha, m, d) in self.cache
            if (model is None or m == model) and (dims is None or d == dims)
        )


def _patch_chunk_store(monkeypatch, store: _InMemoryChunkStore) -> None:
    monkeypatch.setattr("flutterfix.rag.embed.get_missing_embedding_chunks", store.get_missing)
    monkeypatch.setattr("flutterfix.rag.embed.get_cached_embeddings", store.get_cache)
    monkeypatch.setattr("flutterfix.rag.embed.save_cached_embeddings", store.save_cache)
    monkeypatch.setattr("flutterfix.rag.embed.update_chunk_embeddings", store.update_chunks)
    monkeypatch.setattr("flutterfix.rag.embed.count_chunk_embedding_stats", store.count_stats)
    monkeypatch.setattr("flutterfix.rag.embed.count_cached_vectors", store.count_cache)


def _make_chunks(texts: list[str]) -> list[Chunk]:
    out: list[Chunk] = []
    for idx, txt in enumerate(texts, start=1):
        out.append(
            Chunk(
                id=idx,
                document_id=1,
                page_no=1,
                strategy="structure",
                chunk_index=idx - 1,
                text=txt,
                headings=["Docs"],
                token_count=max(1, len(txt) // 4),
                sha256=compute_chunk_hash(txt),
                embedding=None,
            )
        )
    return out


async def test_embed_chunks_cache_hit_miss_and_key_separation(monkeypatch):
    chunks = _make_chunks(["alpha", "beta", "alpha"])  # 2 unique texts across 3 chunks
    store = _InMemoryChunkStore(chunks)
    # Pre-seed cache with a DIFFERENT model and DIFFERENT dims -> must NOT match!
    alpha_sha = compute_chunk_hash("alpha")
    store.cache[(alpha_sha, "other-model", 768)] = _mock_unit_vector(768, 0.5)
    store.cache[(alpha_sha, "fake-embed", 256)] = _mock_unit_vector(256, 0.5)
    _patch_chunk_store(monkeypatch, store)

    session = AsyncMock()
    embedder = FakeEmbedder(model="fake-embed", dims=768, batch_size=2)

    stats1 = await embed_chunks(session, embedder, batch_size=2)
    assert stats1.total_chunks == 3
    assert stats1.embedded == 3
    # Batch 1 misses ["alpha", "beta"] and caches both; Batch 2 ("alpha") hits cache.
    assert stats1.cache_hits == 1
    assert stats1.cache_misses == 2
    assert stats1.api_requests == 1
    assert stats1.remaining == 0

    # Reset Chunk.embedding to None to simulate restoring chunks from cache on re-chunk/backfill
    for c in chunks:
        c.embedding = None

    stats2 = await embed_chunks(session, embedder, batch_size=2)
    assert stats2.embedded == 3
    assert stats2.cache_hits == 3
    assert stats2.cache_misses == 0
    assert stats2.api_requests == 0
    assert stats2.remaining == 0


async def test_embed_chunks_partial_batch_failure_and_safe_resume(monkeypatch):
    chunks = _make_chunks(["chunk one", "chunk two", "chunk three", "chunk four"])
    store = _InMemoryChunkStore(chunks)
    _patch_chunk_store(monkeypatch, store)
    session = AsyncMock()

    class FlakySecondBatchEmbedder(FakeEmbedder):
        async def embed_batch(self, texts):
            if self.api_requests == 1:
                self.api_requests += 1
                raise EmbeddingError("HTTP 500 transient outage", retryable=True)
            return await super().embed_batch(texts)

    embedder = FlakySecondBatchEmbedder(model="fake-embed", dims=768, batch_size=2)
    stats1 = await embed_chunks(session, embedder, batch_size=2)

    # Batch 1 (2 chunks) succeeds; Batch 2 (2 chunks) fails cleanly
    assert stats1.embedded == 2
    assert stats1.failed == 2
    assert stats1.remaining == 2
    assert chunks[0].embedding is not None and chunks[1].embedding is not None
    assert chunks[2].embedding is None and chunks[3].embedding is None

    # Resume with healthy embedder -> embeds only the remaining 2 chunks
    stats2 = await embed_chunks(session, embedder, batch_size=2)
    assert stats2.embedded == 2
    assert stats2.failed == 0
    assert stats2.remaining == 0
    assert all(c.embedding is not None for c in chunks)

    # Run 3 -> 0 remaining, 0 API calls
    stats3 = await embed_chunks(session, embedder, batch_size=2)
    assert stats3.embedded == 0
    assert stats3.api_requests == 0
    assert stats3.remaining == 0


def test_retrieval_eval_hit_mrr_and_dataset_contract():
    rows = load_retrieval_set(Path("eval/retrieval_set.jsonl"))
    assert len(rows) == 10
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]
    assert len(answerable) >= 8
    assert len(unanswerable) >= 1
    q6 = next(r for r in rows if r["question_id"] == "Q06")
    assert q6["answerable"] is False
    assert q6["expect"] == []

    corpus = [
        IndexedChunk(1, "doc-a", "a.md", 1, "StatelessWidget vs StatefulWidget", [1.0, 0.0, 0.0]),
        IndexedChunk(2, "doc-b", "b.md", 1, "Material 3 default", [0.0, 1.0, 0.0]),
        IndexedChunk(3, "doc-c", "c.md", 2, "Unrelated topic", [0.0, 0.0, 1.0]),
    ]
    eval_rows = [
        {
            "question_id": "Q1",
            "question": "Stateless?",
            "answerable": True,
            "expect": [{"external_id": "doc-a", "doc": "a.md", "pages": [1]}],
        },
        {
            "question_id": "Q2",
            "question": "Material 3?",
            "answerable": True,
            "expect": [{"external_id": "doc-b", "doc": "b.md", "pages": [1]}],
        },
        {
            "question_id": "Q6",
            "question": "Shop phone crash?",
            "answerable": False,
            "expect": [],
        },
    ]
    q_vecs = {
        "Q1": [1.0, 0.0, 0.0],  # exact rank 1 match for doc-a
        "Q2": [0.8, 0.6, 0.0],  # rank 1 doc-a (0.8), rank 2 doc-b (0.6) -> RR=0.5
        "Q6": [0.0, 0.0, 0.5],  # best score = 1.0 against doc-c, NOT counted in Hit@5/MRR
    }
    summary = evaluate_retrieval(eval_rows, q_vecs, corpus, model="fake", dims=3, k=5)

    assert summary.answerable_count == 2
    assert summary.unanswerable_count == 1
    assert summary.hit_at_k == 1.0
    assert math.isclose(summary.mrr, 0.75, rel_tol=1e-6)
    assert math.isclose(summary.max_unanswerable_score or 0.0, 1.0, rel_tol=1e-6)

    hits_q2 = retrieve_top_k(q_vecs["Q2"], corpus, k=5)
    assert compute_hit_at_k(hits_q2, eval_rows[1]["expect"], k=5) == 1.0
    assert compute_reciprocal_rank(hits_q2, eval_rows[1]["expect"]) == 0.5
