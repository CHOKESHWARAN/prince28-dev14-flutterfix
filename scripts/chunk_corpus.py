"""Corpus chunking and strategy evaluation CLI (Day 11).

Evaluates both structure-aware and fixed-window chunking strategies across real Flutter
documentation corpus, collects real metrics, and inspects chunks.

Usage:
    uv run python scripts/chunk_corpus.py --compare --limit 50 --inspect 10
    uv run python scripts/chunk_corpus.py --strategy structure --limit 50
    uv run python scripts/chunk_corpus.py --strategy fixed --limit 50
"""

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from flutterfix.config import get_settings
from flutterfix.ingest.parse import parse_file
from flutterfix.rag.chunk import (
    ChunkData,
    chunk_document_pages,
)

MANIFEST_DEFAULT = Path("data/manifest.jsonl")


def load_manifest_records(manifest_path: Path) -> list[dict]:
    """Load unique downloaded files from manifest."""
    if not manifest_path.is_file():
        return []
    records: list[dict] = []
    seen: set[str] = set()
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


def process_strategy(
    records: list[dict],
    strategy: str,
    chunk_size: int,
    chunk_overlap: int,
    output_path: Path | None = None,
) -> tuple[dict, list[tuple[dict, ChunkData]]]:
    """Run specified chunking strategy over loaded records and compute detailed metrics."""
    t0 = time.perf_counter()
    total_chunks = 0
    total_chars = 0
    total_tokens = 0
    code_blocks = 0
    tables_intact = 0
    headings_preserved = 0
    chunk_counts_by_doc: list[int] = []
    chunk_lengths: list[int] = []
    token_counts: list[int] = []
    annotated_chunks: list[tuple[dict, ChunkData]] = []
    out_lines: list[str] = []

    for rec in records:
        file_path = Path(rec["path"])
        try:
            parsed = parse_file(file_path)
        except Exception:
            continue

        doc_chunks = chunk_document_pages(
            parsed.pages,
            strategy=strategy,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

        chunk_counts_by_doc.append(len(doc_chunks))
        total_chunks += len(doc_chunks)

        for c in doc_chunks:
            total_chars += len(c.text)
            total_tokens += c.token_count
            chunk_lengths.append(len(c.text))
            token_counts.append(c.token_count)

            has_code = "```" in c.text
            has_table = "|" in c.text and ("|---" in c.text or "|:--" in c.text)
            if has_code:
                code_blocks += 1
            if has_table:
                tables_intact += 1
            if c.headings:
                headings_preserved += 1

            annotated_chunks.append((rec, c))

            if output_path:
                chunk_rec = {
                    "document_url": rec["url"],
                    "file_path": str(file_path),
                    "title": parsed.title or file_path.stem,
                    **asdict(c),
                }
                out_lines.append(json.dumps(chunk_rec, ensure_ascii=False))

    elapsed = time.perf_counter() - t0

    if output_path and out_lines:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    stats = {
        "strategy": strategy,
        "docs_count": len(records),
        "total_chunks": total_chunks,
        "avg_chunks_per_doc": sum(chunk_counts_by_doc) / max(1, len(chunk_counts_by_doc)),
        "total_chars": total_chars,
        "total_tokens": total_tokens,
        "avg_tokens": total_tokens / max(1, total_chunks),
        "min_tokens": min(token_counts) if token_counts else 0,
        "max_tokens": max(token_counts) if token_counts else 0,
        "avg_chars": sum(chunk_lengths) / max(1, len(chunk_lengths)),
        "min_chars": min(chunk_lengths) if chunk_lengths else 0,
        "max_chars": max(chunk_lengths) if chunk_lengths else 0,
        "code_blocks": code_blocks,
        "code_pct": round(code_blocks / max(1, total_chunks) * 100, 1),
        "tables_intact": tables_intact,
        "table_pct": round(tables_intact / max(1, total_chunks) * 100, 1),
        "headings_preserved": headings_preserved,
        "heading_pct": round(headings_preserved / max(1, total_chunks) * 100, 1),
        "elapsed_seconds": elapsed,
        "docs_per_sec": round(len(records) / max(0.001, elapsed), 1),
    }

    return stats, annotated_chunks


def main() -> int:
    parser = argparse.ArgumentParser(description="Chunk Flutter corpus and evaluate strategies")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT)
    parser.add_argument("--limit", type=int, default=50, help="Number of files to chunk (0=all)")
    parser.add_argument(
        "--strategy",
        choices=["structure", "fixed", "both"],
        default="both",
        help="Chunking strategy to run",
    )
    parser.add_argument(
        "--compare", action="store_true", help="Compare both strategies side-by-side"
    )
    parser.add_argument(
        "--inspect", type=int, default=10, help="Number of sample chunks to inspect"
    )
    parser.add_argument("--chunk-size", type=int, default=None)
    parser.add_argument("--chunk-overlap", type=int, default=None)
    args = parser.parse_args()

    settings = get_settings()
    chunk_size = args.chunk_size or settings.chunk_size
    chunk_overlap = args.chunk_overlap or settings.chunk_overlap

    records = load_manifest_records(args.manifest)
    if not records:
        print(f"[ERROR] No downloaded records found in {args.manifest}")
        return 1

    if args.limit > 0:
        records = records[: args.limit]

    print("=" * 72)
    print("FlutterFix Day 11 — Document Chunking Evaluation & Benchmarks")
    print(f"Corpus Files:   {len(records)}")
    pct = round(chunk_overlap / chunk_size * 100, 1)
    print(f"Chunk Size:     {chunk_size} chars | Overlap: {chunk_overlap} chars (~{pct}%)")
    print("=" * 72)

    do_both = args.compare or args.strategy == "both"

    struct_stats, struct_chunks = None, None
    fixed_stats, fixed_chunks = None, None

    if do_both or args.strategy == "structure":
        out_struct = Path("data/chunks_structure.jsonl")
        print("Running Structure-Aware Chunking...")
        struct_stats, struct_chunks = process_strategy(
            records, "structure", chunk_size, chunk_overlap, out_struct
        )

    if do_both or args.strategy == "fixed":
        out_fixed = Path("data/chunks_fixed.jsonl")
        print("Running Fixed-Window Chunking...")
        fixed_stats, fixed_chunks = process_strategy(
            records, "fixed", chunk_size, chunk_overlap, out_fixed
        )

    # Print comparison table
    if struct_stats and fixed_stats:
        s_min_max_c = f"{struct_stats['min_chars']} / {struct_stats['max_chars']}"
        f_min_max_c = f"{fixed_stats['min_chars']} / {fixed_stats['max_chars']}"
        s_min_max_t = f"{struct_stats['min_tokens']} / {struct_stats['max_tokens']}"
        f_min_max_t = f"{fixed_stats['min_tokens']} / {fixed_stats['max_tokens']}"
        s_code = f"{struct_stats['code_blocks']} ({struct_stats['code_pct']}%)"
        f_code = f"{fixed_stats['code_blocks']} ({fixed_stats['code_pct']}%)"
        s_table = f"{struct_stats['tables_intact']} ({struct_stats['table_pct']}%)"
        f_table = f"{fixed_stats['tables_intact']} ({fixed_stats['table_pct']}%)"
        s_head = f"{struct_stats['headings_preserved']} ({struct_stats['heading_pct']}%)"
        f_head = f"{fixed_stats['headings_preserved']} ({fixed_stats['heading_pct']}%)"
        s_time = f"{struct_stats['elapsed_seconds']:.2f}s"
        f_time = f"{fixed_stats['elapsed_seconds']:.2f}s"
        s_cdoc = f"{struct_stats['avg_chunks_per_doc']:.2f}"
        f_cdoc = f"{fixed_stats['avg_chunks_per_doc']:.2f}"
        s_cchars = f"{struct_stats['avg_chars']:.1f}"
        f_cchars = f"{fixed_stats['avg_chars']:.1f}"
        s_ctok = f"{struct_stats['avg_tokens']:.1f}"
        f_ctok = f"{fixed_stats['avg_tokens']:.1f}"
        s_tput = f"{struct_stats['docs_per_sec']:.1f}"
        f_tput = f"{fixed_stats['docs_per_sec']:.1f}"

        print("\n" + "=" * 72)
        print("STRATEGY COMPARISON TABLE (50 Documents Baseline)")
        print("=" * 72)
        print(f"{'Metric':<34} | {'Structure-Aware':<16} | {'Fixed-Window':<16}")
        print("-" * 72)
        s_tchunks = f"{struct_stats['total_chunks']:<16}"
        f_tchunks = f"{fixed_stats['total_chunks']:<16}"
        print(f"{'Total Chunks Created':<34} | {s_tchunks} | {f_tchunks}")
        print(f"{'Average Chunks / Document':<34} | {s_cdoc:<16} | {f_cdoc:<16}")
        print(f"{'Average Chunk Characters':<34} | {s_cchars:<16} | {f_cchars:<16}")
        print(f"{'Min / Max Chunk Characters':<34} | {s_min_max_c:<16} | {f_min_max_c:<16}")
        print(f"{'Average Tokens / Chunk':<34} | {s_ctok:<16} | {f_ctok:<16}")
        print(f"{'Min / Max Tokens':<34} | {s_min_max_t:<16} | {f_min_max_t:<16}")
        print(f"{'Chunks with Fenced Code Blocks':<34} | {s_code:<16} | {f_code:<16}")
        print(f"{'Chunks with Markdown Tables':<34} | {s_table:<16} | {f_table:<16}")
        print(f"{'Heading Breadcrumb Coverage':<34} | {s_head:<16} | {f_head:<16}")
        print(f"{'Processing Time':<34} | {s_time:<16} | {f_time:<16}")
        print(f"{'Throughput (docs/sec)':<34} | {s_tput:<16} | {f_tput:<16}")
        print("=" * 72)

    # Inspect 10 sample chunks
    inspect_pool = struct_chunks if struct_chunks else fixed_chunks
    if inspect_pool and args.inspect > 0:
        step = max(1, len(inspect_pool) // args.inspect)
        sampled = [inspect_pool[i] for i in range(0, len(inspect_pool), step)][: args.inspect]

        print("\n" + "=" * 72)
        print(f"INSPECTING {len(sampled)} SAMPLE CHUNKS (Strategy: {inspect_pool[0][1].strategy})")
        print("=" * 72)

        for num, (rec, chunk) in enumerate(sampled, start=1):
            file_name = Path(rec["path"]).name
            preview = chunk.text.replace("\n", " ")[:90]
            headings_str = " > ".join(chunk.headings) if chunk.headings else "(none)"
            has_code = "```" in chunk.text
            has_table = "|" in chunk.text and ("|---" in chunk.text or "|:--" in chunk.text)

            header_info = f"[{num:02d}] File: {file_name} | Page: {chunk.page_no}"
            print(f"{header_info} | Index: {chunk.chunk_index}")
            print(f"     Path:    {headings_str}")
            print(
                f"     Size:    {len(chunk.text)} chars | {chunk.token_count} tokens "
                f"| Hash: {chunk.sha256[:12]}..."
            )
            print(f'     Content: Code={has_code} | Table={has_table} | Preview: "{preview}..."')
            print("-" * 72)

    return 0


if __name__ == "__main__":
    sys.exit(main())
