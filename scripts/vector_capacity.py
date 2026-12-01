"""Full-corpus vector storage, token usage, and embedding cost estimation.

Uses actual D11 corpus & chunk measurements (without buffering all chunks in memory)
and projects totals for a target full corpus size (e.g., --full-pages 2500).

Examples:
    uv run python scripts/vector_capacity.py --help
    uv run python scripts/vector_capacity.py --full-pages 2500
"""

import argparse
import json
import sys
from pathlib import Path

from flutterfix.config import get_settings
from flutterfix.ingest.parse import ParseError, parse_file
from flutterfix.rag.chunk import chunk_document_pages, estimate_token_count


def load_unique_manifest_records(manifest_path: Path) -> list[dict]:
    """Load unique downloaded records from manifest without reading file contents yet."""
    if not manifest_path.is_file():
        return []
    seen: set[str] = set()
    records: list[dict] = []
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("status") == "downloaded":
            url = item.get("url")
            path = Path(item.get("path", ""))
            if url and url not in seen and path.is_file():
                seen.add(url)
                records.append(item)
    return records


def measure_corpus_streaming(
    records: list[dict],
    *,
    strategy: str,
    chunk_size: int,
    chunk_overlap: int,
) -> dict[str, float | int]:
    """Stream through corpus files one at a time to measure actual pages, chunks, and tokens."""
    parsed_files = 0
    failed_files = 0
    total_pages = 0
    total_chunks = 0
    total_chunk_chars = 0
    total_chunk_tokens = 0
    raw_bytes = 0

    for rec in records:
        path = Path(rec["path"])
        try:
            raw_bytes += path.stat().st_size
            parsed = parse_file(path)
        except (ParseError, OSError):
            failed_files += 1
            continue

        parsed_files += 1
        total_pages += len(parsed.pages)

        chunks = chunk_document_pages(
            parsed.pages,
            strategy=strategy,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        total_chunks += len(chunks)
        for chunk in chunks:
            total_chunk_chars += len(chunk.text)
            total_chunk_tokens += chunk.token_count or estimate_token_count(chunk.text)

    avg_chunks_per_page = (total_chunks / total_pages) if total_pages else 0.0
    avg_tokens_per_chunk = (total_chunk_tokens / total_chunks) if total_chunks else 0.0
    avg_chars_per_chunk = (total_chunk_chars / total_chunks) if total_chunks else 0.0

    return {
        "manifest_entries": len(records),
        "parsed_files": parsed_files,
        "failed_files": failed_files,
        "total_pages": total_pages,
        "total_chunks": total_chunks,
        "total_chunk_chars": total_chunk_chars,
        "total_chunk_tokens": total_chunk_tokens,
        "raw_mb": raw_bytes / (1024 * 1024),
        "avg_chunks_per_page": avg_chunks_per_page,
        "avg_tokens_per_chunk": avg_tokens_per_chunk,
        "avg_chars_per_chunk": avg_chars_per_chunk,
    }


def project_capacity(
    measured: dict[str, float | int],
    *,
    full_pages: int,
    price_per_1m_usd: float,
    usd_inr: float,
) -> dict[str, float | int]:
    """Project vectors, PostgreSQL storage, API tokens, and cost for target full_pages."""
    avg_chunks_per_page = float(measured["avg_chunks_per_page"])
    avg_tokens_per_chunk = float(measured["avg_tokens_per_chunk"])
    avg_chars_per_chunk = float(measured["avg_chars_per_chunk"])

    est_chunks = round(full_pages * avg_chunks_per_page)
    est_tokens = round(est_chunks * avg_tokens_per_chunk)
    est_text_mb = (est_chunks * avg_chars_per_chunk) / (1024 * 1024)

    def vec_mb(dims: int) -> float:
        return (est_chunks * dims * 4) / (1024 * 1024)

    # Postgres storage = raw vector + ~1.5x pgvector/HNSW index overhead + text + cache row copy
    def total_pg_mb(dims: int) -> float:
        raw_v = vec_mb(dims)
        return raw_v * 2.5 + est_text_mb * 1.2 + raw_v

    est_usd = (est_tokens / 1_000_000) * price_per_1m_usd
    est_inr = est_usd * usd_inr

    return {
        "full_pages": full_pages,
        "est_chunks": est_chunks,
        "est_tokens": est_tokens,
        "est_text_mb": est_text_mb,
        "vec_mb_256": vec_mb(256),
        "vec_mb_768": vec_mb(768),
        "vec_mb_3072": vec_mb(3072),
        "pg_mb_256": total_pg_mb(256),
        "pg_mb_768": total_pg_mb(768),
        "pg_mb_3072": total_pg_mb(3072),
        "est_usd": est_usd,
        "est_inr": est_inr,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compute measured D11/D12 corpus capacity and 2,500-page projections."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("data/manifest.jsonl"),
        help="Manifest JSONL path (default: data/manifest.jsonl).",
    )
    parser.add_argument(
        "--full-pages",
        type=int,
        default=2500,
        help="Target full-corpus page count for projection (default: 2500).",
    )
    parser.add_argument(
        "--price-per-1m",
        type=float,
        default=0.15,
        help="Embedding API price in USD per 1M input tokens (default: 0.15).",
    )
    parser.add_argument(
        "--usd-inr",
        type=float,
        default=0.0,
        help="USD to INR exchange rate (defaults to settings.usd_inr).",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()
    usd_inr = args.usd_inr if args.usd_inr > 0 else settings.usd_inr

    records = load_unique_manifest_records(args.manifest)
    if not records:
        print(f"[ERROR] No downloaded records found in {args.manifest}", file=sys.stderr)
        return 1

    measured = measure_corpus_streaming(
        records,
        strategy=settings.chunk_strategy,
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )
    projected = project_capacity(
        measured,
        full_pages=args.full_pages,
        price_per_1m_usd=args.price_per_1m,
        usd_inr=usd_inr,
    )

    print("=" * 72)
    print("FlutterFix D12 — Vector Capacity & Cost Estimation")
    print("=" * 72)
    print("1. MEASURED ON ACTUAL LOCAL CORPUS (Strategy:", settings.chunk_strategy + ")")
    print(f"   Manifest entries (unique) : {measured['manifest_entries']}")
    print(
        f"   Parsed files              : {measured['parsed_files']} "
        f"(failed: {measured['failed_files']})"
    )
    print(f"   Raw corpus size on disk   : {measured['raw_mb']:.2f} MB")
    print(f"   Parsed pages              : {measured['total_pages']}")
    print(f"   Persisted-style chunks    : {measured['total_chunks']}")
    print(f"   Total chunk tokens (~4c/t): {measured['total_chunk_tokens']:,}")
    print(f"   Avg chunks / page         : {measured['avg_chunks_per_page']:.2f}")
    print(f"   Avg tokens / chunk        : {measured['avg_tokens_per_chunk']:.1f}")
    print("-" * 72)
    print(f"2. PROJECTION FOR TARGET FULL CORPUS ({projected['full_pages']} pages)")
    print(f"   Estimated vectors/chunks  : {projected['est_chunks']:,}")
    print(f"   Estimated API tokens      : {projected['est_tokens']:,}")
    print(
        f"   Vector RAM @ 256 dims     : {projected['vec_mb_256']:.2f} MB "
        f"(est PG total: {projected['pg_mb_256']:.2f} MB)"
    )
    print(
        f"   Vector RAM @ 768 dims     : {projected['vec_mb_768']:.2f} MB "
        f"(est PG total: {projected['pg_mb_768']:.2f} MB)"
    )
    print(
        f"   Vector RAM @ 3072 dims    : {projected['vec_mb_3072']:.2f} MB "
        f"(est PG total: {projected['pg_mb_3072']:.2f} MB)"
    )
    print(
        f"   Est. one-time embed cost  : ${projected['est_usd']:.4f} USD "
        f"/ Rs {projected['est_inr']:.2f} INR"
    )
    print(
        f"   Assumptions               : ${args.price_per_1m:.2f}/1M tokens, "
        f"Rs {usd_inr:.2f}/USD, float32 (4 bytes/dim)"
    )
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
