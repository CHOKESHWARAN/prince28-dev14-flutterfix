"""Embedding providers, vector math, token pacing, and cached batch embedding."""

import asyncio
import hashlib
import logging
import math
import random
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, runtime_checkable

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from flutterfix.config import Settings
from flutterfix.db.chunks import (
    count_cached_vectors,
    count_chunk_embedding_stats,
    ensure_chunk_sha256,
    get_cached_embeddings,
    get_missing_embedding_chunks,
    save_cached_embeddings,
    update_chunk_embeddings,
)

logger = logging.getLogger("flutterfix.rag.embed")

lookup_cache = get_cached_embeddings
count_cached = count_cached_vectors

MAX_WAIT = 60.0
RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}


class EmbeddingError(Exception):
    """Raised when an embedding request fails."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@runtime_checkable
class Embedder(Protocol):
    """Async interface implemented by API, local, and fake embedders."""

    model: str
    dims: int
    api_requests: int

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_one(self, text: str) -> list[float]: ...


def estimate_embedding_tokens(text: str) -> int:
    """Estimate token count for TPM pacing (~4 chars per token)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def normalize_vector(vec: Sequence[float]) -> list[float]:
    """Return L2-normalized vector; zero vectors retain zeros and preserve dimension."""
    if not vec:
        raise ValueError("Cannot normalize an empty vector.")
    floats = [float(x) for x in vec]
    sq_sum = math.fsum(x * x for x in floats)
    norm = math.sqrt(sq_sum)
    if norm == 0.0:
        return [0.0] * len(floats)
    return [x / norm for x in floats]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute exact cosine similarity between two equal-dimension vectors."""
    if not a or not b:
        raise ValueError("Vectors must be non-empty.")
    if len(a) != len(b):
        raise ValueError(f"Dimension mismatch: {len(a)} != {len(b)}")

    dot = math.fsum(float(x) * float(y) for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(math.fsum(float(x) * float(x) for x in a))
    norm_b = math.sqrt(math.fsum(float(y) * float(y) for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    score = dot / (norm_a * norm_b)
    return max(-1.0, min(1.0, score))


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    val = value.strip()
    if val.replace(".", "", 1).isdigit():
        return max(0.0, float(val))
    try:
        when = parsedate_to_datetime(val)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class TokenBucketPacer:
    """Token-per-minute pacer using monotonic clock and injectable async sleep."""

    def __init__(
        self,
        tpm: int = 25000,
        *,
        initial_tokens: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if tpm < 1:
            raise ValueError("tpm must be >= 1")
        self.tpm = float(tpm)
        self.rate_per_sec = self.tpm / 60.0
        self._tokens = self.tpm if initial_tokens is None else min(self.tpm, float(initial_tokens))
        self._clock = clock
        self._sleep = sleep
        self._last = self._clock()
        self.total_slept = 0.0

    async def acquire(self, tokens: int) -> float:
        """Wait if needed so sustained usage stays within the TPM budget."""
        if tokens <= 0:
            return 0.0
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.tpm, self._tokens + elapsed * self.rate_per_sec)
        self._last = now

        needed = min(float(tokens), self.tpm)
        waited = 0.0
        if self._tokens < needed:
            deficit = needed - self._tokens
            waited = deficit / self.rate_per_sec
            await self._sleep(waited)
            self.total_slept += waited
            self._tokens = 0.0
            self._last = self._clock()
        else:
            self._tokens -= needed
        return waited


class _OpenAICompatEmbedMixin:
    """Shared OpenAI-compatible /embeddings request, retry, and validation logic."""

    model: str
    dims: int
    batch_size: int
    api_requests: int
    _url: str
    _headers: dict[str, str]
    _client: httpx.AsyncClient
    _owns_client: bool
    _max_attempts: int
    _sleep: Callable[[float], Awaitable[None]]
    _pacer: TokenBucketPacer | None
    _item_pacer: TokenBucketPacer | None

    @staticmethod
    def _http_error(response: httpx.Response, provider_label: str) -> EmbeddingError:
        code = response.status_code
        retry_after = _parse_retry_after(response.headers.get("retry-after"))
        if retry_after is None and code == 429:
            match = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', response.text)
            if match:
                retry_after = float(match.group(1))
        return EmbeddingError(
            f"{provider_label} HTTP {code}: {response.text[:400]}",
            retryable=code in RETRYABLE_STATUS_CODES or code >= 500,
            retry_after=retry_after,
        )

    def _parse_response(self, data: Any, expected_count: int) -> list[list[float]]:
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise EmbeddingError(
                "Malformed embedding response: missing 'data' list", retryable=False
            )

        items = data["data"]
        if len(items) != expected_count:
            raise EmbeddingError(
                f"Expected {expected_count} embeddings, received {len(items)}",
                retryable=False,
            )

        ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
        vectors: list[list[float]] = []
        for idx, item in enumerate(ordered):
            raw_vec = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(raw_vec, list) or not raw_vec:
                raise EmbeddingError(
                    f"Malformed or empty vector at index {idx}",
                    retryable=False,
                )
            if len(raw_vec) != self.dims:
                raise EmbeddingError(
                    f"Embedding dimension mismatch for {self.model}: "
                    f"expected {self.dims}, got {len(raw_vec)}",
                    retryable=False,
                )
            vectors.append(normalize_vector([float(x) for x in raw_vec]))
        return vectors

    async def _post_batch(
        self,
        batch: Sequence[str],
        *,
        provider_label: str,
        include_dimensions: bool = True,
    ) -> list[list[float]]:
        payload: dict[str, Any] = {
            "model": self.model,
            "input": list(batch),
        }
        if include_dimensions:
            payload["dimensions"] = self.dims

        if self._pacer:
            est_tokens = sum(estimate_embedding_tokens(t) for t in batch)
            await self._pacer.acquire(est_tokens)
        if self._item_pacer:
            await self._item_pacer.acquire(len(batch))

        last_err: EmbeddingError | None = None
        for attempt in range(1, self._max_attempts + 1):
            self.api_requests += 1
            try:
                resp = await self._client.post(self._url, headers=self._headers, json=payload)
            except httpx.TransportError as exc:
                last_err = EmbeddingError(
                    f"{provider_label} connection error at {self._url}: {type(exc).__name__}",
                    retryable=True,
                )
                if attempt == self._max_attempts:
                    raise last_err from exc
                wait = min(MAX_WAIT, random.uniform(0.0, 2**attempt))
                await self._sleep(wait)
                continue

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise EmbeddingError(
                        f"{provider_label} returned invalid JSON",
                        retryable=False,
                    ) from exc
                return self._parse_response(data, len(batch))

            last_err = self._http_error(resp, provider_label)
            if not last_err.retryable or attempt == self._max_attempts:
                raise last_err

            backoff = random.uniform(0.0, float(2**attempt))
            min_429_wait = 20.0 * attempt if "HTTP 429" in str(last_err) else 0.0
            wait = min(MAX_WAIT, max(backoff, min_429_wait, last_err.retry_after or 0.0))
            await self._sleep(wait)

        assert last_err is not None
        raise last_err

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class ApiEmbedder(_OpenAICompatEmbedMixin):
    """Gemini / OpenAI-compatible HTTP embedding client with TPM pacing and retries."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-embedding-001",
        dims: int = 768,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai",
        batch_size: int = 16,
        tpm: int = 25000,
        ipm: int = 0,
        timeout: float = 30.0,
        max_attempts: int = 3,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        include_dimensions: bool = True,
    ) -> None:
        if dims < 1:
            raise ValueError("dims must be >= 1")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.api_key = api_key
        self.model = model
        self.dims = dims
        self.batch_size = batch_size
        self.api_requests = 0
        self._include_dimensions = include_dimensions
        self._url = base_url.rstrip("/") + "/embeddings"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0))
        self._max_attempts = max(1, max_attempts)
        self._sleep = sleep
        self._pacer = (
            TokenBucketPacer(
                tpm,
                initial_tokens=min(float(tpm), 4000.0),
                clock=clock,
                sleep=sleep,
            )
            if tpm > 0
            else None
        )
        self._item_pacer = (
            TokenBucketPacer(
                ipm,
                initial_tokens=min(float(ipm), float(batch_size)),
                clock=clock,
                sleep=sleep,
            )
            if ipm > 0
            else None
        )

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.api_key:
            raise EmbeddingError("Embedding API key is not configured.", retryable=False)

        results: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vecs = await self._post_batch(
                batch,
                provider_label="ApiEmbedder",
                include_dimensions=self._include_dimensions,
            )
            results.extend(vecs)
        return results

    async def embed_one(self, text: str) -> list[float]:
        vecs = await self.embed_batch([text])
        return vecs[0]


class LocalEmbedder(_OpenAICompatEmbedMixin):
    """Optional local OpenAI/Ollama-compatible embedding adapter using HTTPX only."""

    def __init__(
        self,
        *,
        model: str = "nomic-embed-text",
        dims: int = 768,
        base_url: str = "http://localhost:11434/v1",
        batch_size: int = 16,
        timeout: float = 30.0,
        max_attempts: int = 2,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        include_dimensions: bool = False,
    ) -> None:
        if dims < 1:
            raise ValueError("dims must be >= 1")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.model = model
        self.dims = dims
        self.batch_size = batch_size
        self.api_requests = 0
        self._include_dimensions = include_dimensions
        self._url = base_url.rstrip("/") + "/embeddings"
        self._headers = {}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0))
        self._max_attempts = max(1, max_attempts)
        self._sleep = sleep
        self._pacer = None
        self._item_pacer = None

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        results: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vecs = await self._post_batch(
                batch,
                provider_label="LocalEmbedder",
                include_dimensions=self._include_dimensions,
            )
            results.extend(vecs)
        return results

    async def embed_one(self, text: str) -> list[float]:
        vecs = await self.embed_batch([text])
        return vecs[0]


class FakeEmbedder:
    """Deterministic test embedder with zero network calls and no API key needed."""

    def __init__(
        self,
        *,
        model: str = "fake-embed",
        dims: int = 768,
        batch_size: int = 16,
    ) -> None:
        if dims < 1:
            raise ValueError("dims must be >= 1")
        self.model = model
        self.dims = dims
        self.batch_size = batch_size
        self.api_requests = 0
        self.calls: list[list[str]] = []

    def _vector_for(self, text: str) -> list[float]:
        # Produce deterministic, text-sensitive signed components via SHA-256 counter mode
        raw: list[float] = []
        counter = 0
        seed = f"{self.model}:{self.dims}:{text}".encode()
        while len(raw) < self.dims:
            digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for i in range(0, len(digest), 2):
                val = int.from_bytes(digest[i : i + 2], "big")
                raw.append((val / 32767.5) - 1.0)
                if len(raw) == self.dims:
                    break
            counter += 1
        return normalize_vector(raw)

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            self.api_requests += 1
            self.calls.append(batch)
            out.extend(self._vector_for(t) for t in batch)
        return out

    async def embed_one(self, text: str) -> list[float]:
        vecs = await self.embed_batch([text])
        return vecs[0]


def build_embedder(settings: Settings, *, client: httpx.AsyncClient | None = None) -> ApiEmbedder:
    """Construct configured ApiEmbedder from Settings (using embed_api_key / GEMINI_API_KEY)."""
    api_key = settings.embed_api_key or settings.gemini_api_key
    return ApiEmbedder(
        api_key=api_key,
        model=settings.embed_model,
        dims=settings.embed_dims,
        base_url=settings.embed_base_url,
        batch_size=settings.embed_batch,
        tpm=settings.embed_tpm,
        ipm=settings.embed_ipm,
        client=client,
    )


@dataclass
class EmbedStats:
    """Summary counters for an embed_chunks execution."""

    total_chunks: int = 0
    already_embedded: int = 0
    embedded: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    api_requests: int = 0
    failed: int = 0
    remaining: int = 0
    cached_total: int = 0
    errors: list[str] = field(default_factory=list)


async def embed_chunks(
    session: AsyncSession,
    embedder: Embedder,
    *,
    batch_size: int = 16,
    limit: int | None = None,
    strategy: str | None = None,
    document_id: int | None = None,
    on_progress: Callable[["EmbedStats"], None] | None = None,
) -> EmbedStats:
    """Embed persisted chunks missing vectors in bounded batches using embedding_cache."""
    pre_stats = await count_chunk_embedding_stats(
        session, strategy=strategy, document_id=document_id
    )
    stats = EmbedStats(
        total_chunks=pre_stats["total"],
        already_embedded=pre_stats["embedded"],
    )

    if embedder.dims != 768:
        raise EmbeddingError(
            f"Chunk.embedding requires 768 dimensions, cannot store {embedder.dims}-dim vectors.",
            retryable=False,
        )

    start_requests = embedder.api_requests
    after_id = 0
    processed_target = 0
    consecutive_failures = 0

    while True:
        fetch_size = batch_size
        if limit is not None:
            left = limit - processed_target
            if left <= 0:
                break
            fetch_size = min(batch_size, left)

        batch = await get_missing_embedding_chunks(
            session,
            limit=fetch_size,
            strategy=strategy,
            document_id=document_id,
            after_id=after_id,
        )
        if not batch:
            break

        after_id = batch[-1].id
        processed_target += len(batch)

        chunk_hashes = [await ensure_chunk_sha256(c) for c in batch]
        cached = await get_cached_embeddings(session, chunk_hashes, embedder.model, embedder.dims)

        hit_updates: list[tuple[int, list[float]]] = []
        miss_chunks = []
        miss_hashes: list[str] = []

        for chunk, sha in zip(batch, chunk_hashes, strict=True):
            if sha in cached:
                hit_updates.append((chunk.id, normalize_vector(cached[sha])))
                stats.cache_hits += 1
            else:
                miss_chunks.append((chunk, sha))
                miss_hashes.append(sha)
                stats.cache_misses += 1

        # Phase A: restore cache hits first so API outages don't block cached restorations
        if hit_updates:
            await update_chunk_embeddings(session, hit_updates, expected_dims=embedder.dims)
            await session.commit()
            stats.embedded += len(hit_updates)

        # Phase B: embed unique misses and commit batch atomically
        if miss_chunks:
            unique_texts: list[str] = []
            unique_hashes: list[str] = []
            seen_miss: set[str] = set()
            for chunk, sha in miss_chunks:
                if sha not in seen_miss:
                    seen_miss.add(sha)
                    unique_hashes.append(sha)
                    unique_texts.append(chunk.text)

            try:
                new_vectors = await embedder.embed_batch(unique_texts)
                if len(new_vectors) != len(unique_hashes):
                    raise EmbeddingError(
                        f"Embedder returned {len(new_vectors)} vectors "
                        f"for {len(unique_hashes)} inputs",
                        retryable=False,
                    )
                normalized = [normalize_vector(v) for v in new_vectors]
                vec_by_hash = dict(zip(unique_hashes, normalized, strict=True))

                await save_cached_embeddings(
                    session,
                    list(zip(unique_hashes, normalized, strict=True)),
                    embedder.model,
                    embedder.dims,
                )
                miss_chunks_updates = [(chunk.id, vec_by_hash[sha]) for chunk, sha in miss_chunks]
                await update_chunk_embeddings(
                    session, miss_chunks_updates, expected_dims=embedder.dims
                )
                await session.commit()
                stats.embedded += len(miss_chunks_updates)
                consecutive_failures = 0
            except Exception as exc:
                await session.rollback()
                stats.failed += len(miss_chunks)
                stats.errors.append(str(exc)[:300])
                consecutive_failures += 1
                logger.warning("Failed embedding batch (%d chunks): %s", len(miss_chunks), exc)
                if (
                    isinstance(exc, EmbeddingError) and not exc.retryable and "API key" in str(exc)
                ) or consecutive_failures >= 3:
                    break

        if on_progress is not None:
            on_progress(stats)

    post_stats = await count_chunk_embedding_stats(
        session, strategy=strategy, document_id=document_id
    )
    stats.remaining = post_stats["missing"]
    stats.api_requests = embedder.api_requests - start_requests
    stats.cached_total = await count_cached_vectors(
        session, model=embedder.model, dims=embedder.dims
    )
    return stats
