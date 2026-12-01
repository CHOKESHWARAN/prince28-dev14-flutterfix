"""Embed persisted chunks missing vectors using embedding_cache and bounded batches.

Examples:
    uv run python scripts/embed_corpus.py --help
    uv run python scripts/embed_corpus.py --limit 32
    uv run python scripts/embed_corpus.py
"""

import argparse
import asyncio
import sys
import time

from flutterfix.config import get_settings
from flutterfix.db.session import make_engine, make_sessionmaker
from flutterfix.rag.embed import ApiEmbedder, EmbeddingError, embed_chunks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Embed persisted chunks missing vectors with cache reuse."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum missing chunks to process in this run (0 = all remaining).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=0,
        help="Chunks per API batch (defaults to settings.embed_batch).",
    )
    parser.add_argument(
        "--strategy",
        choices=["structure", "fixed"],
        default=None,
        help="Optional chunking strategy filter.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Embedding model override (defaults to settings.embed_model).",
    )
    return parser


async def run_embed(args: argparse.Namespace) -> int:
    settings = get_settings()
    api_key = settings.embed_api_key or settings.gemini_api_key
    if not api_key:
        print(
            "[ERROR] Embedding API key is not configured (set GEMINI_API_KEY or EMBED_API_KEY).",
            file=sys.stderr,
        )
        return 1

    model = args.model or settings.embed_model
    batch_size = args.batch_size or settings.embed_batch
    limit = args.limit if args.limit and args.limit > 0 else None

    engine = make_engine(settings)
    sessionmaker = make_sessionmaker(engine)
    embedder = ApiEmbedder(
        api_key=api_key,
        model=model,
        dims=settings.embed_dims,
        base_url=settings.embed_base_url,
        batch_size=batch_size,
        tpm=settings.embed_tpm,
        ipm=settings.embed_ipm,
    )

    started = time.monotonic()
    try:
        async with sessionmaker() as session:
            print(
                f"Embedding chunks: model={embedder.model} dims={embedder.dims} "
                f"batch_size={batch_size} limit={limit or 'all'}"
            )

            def _log_progress(st) -> None:
                done_now = st.already_embedded + st.embedded
                if done_now % (batch_size * 5) == 0 or st.failed > 0:
                    print(
                        f"... embedded={done_now}/{st.total_chunks} "
                        f"(hits={st.cache_hits} misses={st.cache_misses} failed={st.failed})",
                        flush=True,
                    )

            stats = await embed_chunks(
                session,
                embedder,
                batch_size=batch_size,
                limit=limit,
                strategy=args.strategy,
                on_progress=_log_progress,
            )
    except EmbeddingError as exc:
        print(f"[ERROR] Embedding failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[ERROR] Database or runtime failure: {exc}", file=sys.stderr)
        return 1
    finally:
        await embedder.aclose()
        await engine.dispose()

    elapsed = time.monotonic() - started
    total_embedded = stats.already_embedded + stats.embedded
    print("\n" + "=" * 64)
    print("FlutterFix D12 — Corpus Embedding Summary")
    print("=" * 64)
    print(f"Total chunks          : {stats.total_chunks}")
    print(f"Embedded chunks       : {total_embedded} (newly embedded: {stats.embedded})")
    print(f"Cache hits            : {stats.cache_hits}")
    print(f"Cache misses          : {stats.cache_misses}")
    print(f"API requests          : {stats.api_requests}")
    print(f"Failed chunks         : {stats.failed}")
    print(f"Remaining chunks      : {stats.remaining}")
    print(f"Cached vectors (model): {stats.cached_total}")
    print(f"Elapsed seconds       : {elapsed:.2f}s")
    print("=" * 64)
    if stats.errors:
        print("Errors encountered:")
        for err in stats.errors[:5]:
            print(f"  - {err}")
    return 0 if stats.failed == 0 else 2


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(run_embed(args))


if __name__ == "__main__":
    sys.exit(main())
