"""Compare embedding models (e.g., gemini-embedding-001 vs gemini-embedding-2) on retrieval eval.

Examples:
    uv run python scripts/compare_embeddings.py --help
    uv run python scripts/compare_embeddings.py --specs gemini-embedding-001:768
"""

import argparse
import asyncio
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select

from flutterfix.config import get_settings
from flutterfix.db.chunks import get_cached_embeddings, save_cached_embeddings
from flutterfix.db.models import Chunk, Document
from flutterfix.db.session import make_engine, make_sessionmaker
from flutterfix.rag.chunk import compute_chunk_hash
from flutterfix.rag.embed import ApiEmbedder, EmbeddingError, normalize_vector
from flutterfix.rag.eval import (
    IndexedChunk,
    RetrievalEvalSummary,
    evaluate_retrieval,
    load_retrieval_set,
)


def parse_spec(spec: str, default_dims: int) -> tuple[str, int]:
    """Parse 'model:dims' or 'model' specification."""
    if ":" in spec:
        model, dims_str = spec.rsplit(":", 1)
        return model.strip(), int(dims_str.strip())
    return spec.strip(), default_dims


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare embedding models on the 10-question retrieval evaluation set."
    )
    parser.add_argument(
        "--eval-file",
        type=Path,
        default=Path("eval/retrieval_set.jsonl"),
        help="Path to retrieval evaluation JSONL file.",
    )
    parser.add_argument(
        "--specs",
        nargs="+",
        default=None,
        help="Model specs as model:dims (defaults to primary & compare models).",
    )
    parser.add_argument(
        "--strategy",
        choices=["structure", "fixed"],
        default="structure",
        help="Chunking strategy to load from PostgreSQL.",
    )
    parser.add_argument(
        "--max-chunks",
        type=int,
        default=0,
        help="Optional cap on chunks evaluated from DB (0 = all chunks).",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Top-k results to retrieve per question (default: 5).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=0,
        help="Chunks per API batch (defaults to settings.embed_batch).",
    )
    parser.add_argument(
        "--per-doc-cap",
        type=int,
        default=0,
        help="Optional cap on chunks taken per target document when --max-chunks > 0.",
    )
    return parser


async def load_corpus_chunks(
    session,
    *,
    strategy: str,
    max_chunks: int = 0,
    per_doc_cap: int = 0,
    priority_external_ids: Sequence[str] | None = None,
) -> list[tuple[int, str, str, int | None, str, str]]:
    """Stream persisted chunks + document names in bounded batches without buffering vectors."""
    out: list[tuple[int, str, str, int | None, str, str]] = []
    seen_ids: set[int] = set()
    doc_counts: dict[str, int] = {}
    page_size = 200

    async def _fetch_filtered(*, include_priority_only: bool, exclude_priority: bool) -> None:
        after_id = 0
        while True:
            fetch_limit = page_size
            if max_chunks > 0:
                left = max_chunks - len(out)
                if left <= 0:
                    break
                if not (include_priority_only and per_doc_cap > 0):
                    fetch_limit = min(page_size, left)

            stmt = (
                select(
                    Chunk.id,
                    Document.external_id,
                    Document.metadata_["path"].astext,
                    Document.title,
                    Chunk.page_no,
                    Chunk.text,
                    Chunk.sha256,
                )
                .join(Document, Chunk.document_id == Document.id)
                .where(Chunk.strategy == strategy, Chunk.id > after_id)
            )
            if include_priority_only and priority_external_ids:
                stmt = stmt.where(Document.external_id.in_(list(priority_external_ids)))
            elif exclude_priority and priority_external_ids:
                stmt = stmt.where(Document.external_id.notin_(list(priority_external_ids)))

            stmt = stmt.order_by(Chunk.id.asc()).limit(fetch_limit)
            rows = (await session.execute(stmt)).all()
            if not rows:
                break

            for cid, ext_id, path_str, title, page_no, text, sha in rows:
                after_id = cid
                if max_chunks > 0 and len(out) >= max_chunks:
                    return
                if cid in seen_ids:
                    continue
                if (
                    include_priority_only
                    and per_doc_cap > 0
                    and doc_counts.get(ext_id, 0) >= per_doc_cap
                ):
                    continue
                seen_ids.add(cid)
                doc_counts[ext_id] = doc_counts.get(ext_id, 0) + 1
                doc_name = Path(path_str).name if path_str else title
                out.append((cid, ext_id, doc_name, page_no, text, sha or compute_chunk_hash(text)))

    if max_chunks > 0 and priority_external_ids:
        await _fetch_filtered(include_priority_only=True, exclude_priority=False)
        if len(out) < max_chunks:
            await _fetch_filtered(include_priority_only=False, exclude_priority=True)
    else:
        await _fetch_filtered(include_priority_only=False, exclude_priority=False)

    return out


async def evaluate_model_spec(
    session,
    *,
    model: str,
    dims: int,
    eval_rows: list[dict],
    raw_chunks: list[tuple[int, str, str, int | None, str, str]],
    api_key: str,
    base_url: str,
    batch_size: int,
    tpm: int,
    ipm: int,
    top_k: int,
) -> tuple[RetrievalEvalSummary, float, int]:
    """Embed missing chunk & query vectors via model-specific cache and score Hit@k/MRR."""
    embedder = ApiEmbedder(
        api_key=api_key,
        model=model,
        dims=dims,
        base_url=base_url,
        batch_size=batch_size,
        tpm=tpm,
        ipm=ipm,
    )
    started = time.monotonic()
    try:
        # 1. Resolve corpus chunk vectors via model+dims cache (never mutates Chunk.embedding)
        indexed: list[IndexedChunk] = []
        for start in range(0, len(raw_chunks), batch_size):
            batch = raw_chunks[start : start + batch_size]
            hashes = [item[5] for item in batch]
            cached = await get_cached_embeddings(session, hashes, model, dims)

            missing_unique: dict[str, str] = {}
            for _, _, _, _, text, sha in batch:
                if sha not in cached and sha not in missing_unique:
                    missing_unique[sha] = text

            if missing_unique:
                m_hashes = list(missing_unique.keys())
                m_texts = [missing_unique[h] for h in m_hashes]
                new_vecs = [normalize_vector(v) for v in await embedder.embed_batch(m_texts)]
                await save_cached_embeddings(
                    session, list(zip(m_hashes, new_vecs, strict=True)), model, dims
                )
                await session.commit()
                for h, v in zip(m_hashes, new_vecs, strict=True):
                    cached[h] = v

            for cid, ext_id, doc_name, page_no, text, sha in batch:
                indexed.append(
                    IndexedChunk(
                        chunk_id=cid,
                        external_id=ext_id,
                        doc_name=doc_name,
                        page_no=page_no,
                        text=text,
                        vector=cached[sha],
                    )
                )

        # 2. Embed evaluation questions (cache by question sha256 too)
        q_hashes = [compute_chunk_hash(r["question"]) for r in eval_rows]
        q_cached = await get_cached_embeddings(session, q_hashes, model, dims)
        q_missing_hashes: list[str] = []
        q_missing_texts: list[str] = []
        seen_qh: set[str] = set()
        for r, qh in zip(eval_rows, q_hashes, strict=True):
            if qh not in q_cached and qh not in seen_qh:
                seen_qh.add(qh)
                q_missing_hashes.append(qh)
                q_missing_texts.append(r["question"])

        if q_missing_texts:
            q_vecs = [normalize_vector(v) for v in await embedder.embed_batch(q_missing_texts)]
            await save_cached_embeddings(
                session, list(zip(q_missing_hashes, q_vecs, strict=True)), model, dims
            )
            await session.commit()
            for qh, v in zip(q_missing_hashes, q_vecs, strict=True):
                q_cached[qh] = v

        query_vectors = {
            r["question_id"]: q_cached[qh] for r, qh in zip(eval_rows, q_hashes, strict=True)
        }

        summary = evaluate_retrieval(
            eval_rows,
            query_vectors,
            indexed,
            model=model,
            dims=dims,
            k=top_k,
        )
        elapsed = time.monotonic() - started
        return summary, elapsed, embedder.api_requests
    finally:
        await embedder.aclose()


def choose_best_model(
    results: list[tuple[RetrievalEvalSummary, float, int]],
) -> RetrievalEvalSummary:
    """Rank models primarily by Hit@5, then MRR, then lower dimensionality."""
    ordered = sorted(
        results,
        key=lambda item: (-item[0].hit_at_k, -item[0].mrr, item[0].dims),
    )
    return ordered[0][0]


async def run_comparison(args: argparse.Namespace) -> int:
    settings = get_settings()
    api_key = settings.embed_api_key or settings.gemini_api_key
    if not api_key:
        print(
            "[ERROR] Embedding API key not configured (set GEMINI_API_KEY or EMBED_API_KEY).",
            file=sys.stderr,
        )
        return 1

    eval_rows = load_retrieval_set(args.eval_file)
    default_specs = [
        f"{settings.embed_model}:{settings.embed_dims}",
        f"{settings.embed_compare_model}:{settings.embed_dims}",
    ]
    specs = [parse_spec(s, settings.embed_dims) for s in (args.specs or default_specs)]

    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)

    try:
        async with sessionmaker() as session:
            priority_ids = sorted(
                {
                    t["external_id"]
                    for r in eval_rows
                    for t in (r.get("expect") or [])
                    if t.get("external_id")
                }
            )
            raw_chunks = await load_corpus_chunks(
                session,
                strategy=args.strategy,
                max_chunks=args.max_chunks,
                per_doc_cap=args.per_doc_cap,
                priority_external_ids=priority_ids,
            )
            if not raw_chunks:
                print(
                    "[ERROR] No chunks found in PostgreSQL. Ingest and chunk documents first.",
                    file=sys.stderr,
                )
                return 1

            batch_size = args.batch_size or settings.embed_batch
            results: list[tuple[RetrievalEvalSummary, float, int]] = []
            for model, dims in specs:
                print(f"Evaluating {model} (dims={dims}) on {len(raw_chunks)} chunks...")
                try:
                    res = await evaluate_model_spec(
                        session,
                        model=model,
                        dims=dims,
                        eval_rows=eval_rows,
                        raw_chunks=raw_chunks,
                        api_key=api_key,
                        base_url=settings.embed_base_url,
                        batch_size=batch_size,
                        tpm=settings.embed_tpm,
                        ipm=settings.embed_ipm,
                        top_k=args.top_k,
                    )
                    results.append(res)
                except EmbeddingError as exc:
                    print(f"[WARN] Model {model} ({dims} dims) failed: {exc}", file=sys.stderr)

            if not results:
                print("[ERROR] All evaluated models failed.", file=sys.stderr)
                return 1

            print("\n" + "=" * 84)
            print("MODEL COMPARISON SUMMARY")
            print("=" * 84)
            header = (
                f"{'Model':<22} | {'Dims':<4} | {'Hit@5':<6} | {'MRR':<6} | "
                f"{'Med.Best':<8} | {'Unans.Max':<9} | {'Reqs':<5} | {'VecMB':<5} | {'Time'}"
            )
            print(header)
            print("-" * 88)
            for summary, elapsed, reqs in results:
                vec_mb = (len(raw_chunks) * summary.dims * 4) / (1024 * 1024)
                unans = (
                    f"{summary.max_unanswerable_score:.4f}"
                    if summary.max_unanswerable_score is not None
                    else "n/a"
                )
                print(
                    f"{summary.model:<22} | {summary.dims:<4} | {summary.hit_at_k:<6.4f} | "
                    f"{summary.mrr:<6.4f} | {summary.median_answerable_best_score:<8.4f} | "
                    f"{unans:<9} | {reqs:<5} | {vec_mb:<5.2f} | {elapsed:.2f}s"
                )

            for summary, _elapsed, _reqs in results:
                print("\n" + "-" * 84)
                print(f"TOP-{args.top_k} RESULTS: {summary.model} ({summary.dims} dims)")
                print("-" * 84)
                for qres in summary.per_question:
                    tag = "ANS" if qres.answerable else "UNANS"
                    print(
                        f"[{qres.question_id} | {tag}] {qres.question[:68]} "
                        f"(Hit@5={qres.hit_at_k}, RR={qres.reciprocal_rank}, "
                        f"best={qres.best_score:.4f})"
                    )
                    for hit in qres.hits:
                        print(
                            f"   #{hit.rank} score={hit.score:.4f} "
                            f"{hit.doc_name} (p.{hit.page_no}) | {hit.preview[:65]}"
                        )

            best = choose_best_model(results)
            print("\n" + "=" * 84)
            print(
                f"RECOMMENDED MODEL: {best.model} ({best.dims} dims) "
                f"[Hit@5={best.hit_at_k:.4f}, MRR={best.mrr:.4f}]"
            )
            print("=" * 84)
    except Exception as exc:
        print(f"[ERROR] Comparison failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(run_comparison(args))


if __name__ == "__main__":
    sys.exit(main())
