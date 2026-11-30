"""Chunk parsed corpus files or database documents into retrieval chunks (Day 11).

Usage:
    uv run python scripts/chunk_corpus.py
    uv run python scripts/chunk_corpus.py --limit 50
    uv run python scripts/chunk_corpus.py --output data/chunks.jsonl
"""

import argparse
import json
import sys
import time
from pathlib import Path

from flutterfix.config import get_settings
from flutterfix.ingest.parse import parse_file
from flutterfix.rag.chunk import chunk_text

MANIFEST_DEFAULT = Path("data/manifest.jsonl")
OUTPUT_DEFAULT = Path("data/chunks.jsonl")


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Chunk Flutter corpus documents into RAG chunks")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=MANIFEST_DEFAULT,
        help="Path to data/manifest.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_DEFAULT,
        help="Path to output chunks JSONL file",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Max number of documents to chunk (0 = all)",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="Override chunk size (default: from config)",
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=None,
        help="Override chunk overlap (default: from config)",
    )
    args = parser.parse_args()

    settings = get_settings()
    chunk_size = args.chunk_size or settings.chunk_size
    chunk_overlap = args.chunk_overlap or settings.chunk_overlap
    overlap_pct = round(chunk_overlap / chunk_size * 100, 1)

    print("=" * 60)
    print("FlutterFix Day 11 — Document Chunking Pipeline")
    print(f"Target size:    {chunk_size} chars")
    print(f"Target overlap: {chunk_overlap} chars (~{overlap_pct}%)")
    print(f"Output:         {args.output}")
    print("=" * 60)

    records = load_manifest_records(args.manifest)
    if not records:
        print(f"[ERROR] No downloaded records found in {args.manifest}")
        return 1

    if args.limit > 0:
        records = records[: args.limit]

    print(f"Processing {len(records)} documents...")

    t0 = time.perf_counter()
    total_chunks = 0
    total_chars = 0
    total_tokens = 0
    code_blocks = 0
    headings_preserved = 0
    chunk_counts_by_doc: list[int] = []
    chunk_lengths: list[int] = []

    out_lines: list[str] = []

    for idx, rec in enumerate(records, start=1):
        file_path = Path(rec["path"])
        url = rec["url"]
        try:
            parsed = parse_file(file_path)
            full_text = "\n\n".join(p.text for p in parsed.pages if p.text)
            headings = [h for p in parsed.pages for h in p.headings]
        except Exception as exc:
            print(f"  [WARN] Could not parse {file_path}: {exc}")
            continue

        doc_chunks = chunk_text(
            full_text,
            headings=headings,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

        chunk_counts_by_doc.append(len(doc_chunks))
        total_chunks += len(doc_chunks)

        for c in doc_chunks:
            total_chars += len(c.text)
            total_tokens += c.token_count
            chunk_lengths.append(len(c.text))
            if "```" in c.text:
                code_blocks += 1
            if c.headings:
                headings_preserved += 1

            chunk_record = {
                "document_url": url,
                "file_path": str(file_path),
                "chunk_index": c.chunk_index,
                "text": c.text,
                "headings": c.headings,
                "token_count": c.token_count,
                "char_count": len(c.text),
            }
            out_lines.append(json.dumps(chunk_record, ensure_ascii=False))

        if idx % 10 == 0 or idx == len(records):
            print(f"  [{idx}/{len(records)}] {file_path.name} -> {len(doc_chunks)} chunks")

    elapsed = time.perf_counter() - t0

    # Write output JSONL
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    # Compute summary statistics
    avg_chunks = sum(chunk_counts_by_doc) / max(1, len(chunk_counts_by_doc))
    avg_len = sum(chunk_lengths) / max(1, len(chunk_lengths))
    min_len = min(chunk_lengths) if chunk_lengths else 0
    max_len = max(chunk_lengths) if chunk_lengths else 0
    avg_tokens = total_tokens / max(1, total_chunks)
    code_pct = round(code_blocks / max(1, total_chunks) * 100, 1)
    head_pct = round(headings_preserved / max(1, total_chunks) * 100, 1)
    rate = round(len(records) / max(0.01, elapsed), 1)

    print("\n" + "=" * 60)
    print("D11 Chunking Summary Statistics")
    print("=" * 60)
    print(f"Documents processed:       {len(records)}")
    print(f"Total chunks created:      {total_chunks}")
    print(f"Average chunks per doc:    {avg_chunks:.2f}")
    print(f"Total characters:          {total_chars:,}")
    print(f"Total tokens (estimated):  {total_tokens:,}")
    print(f"Average tokens per chunk:  {avg_tokens:.1f}")
    print(f"Average chunk characters:  {avg_len:.1f} (min: {min_len}, max: {max_len})")
    print(f"Chunks with code blocks:   {code_blocks} ({code_pct}%)")
    print(f"Chunks with headings:      {headings_preserved} ({head_pct}%)")
    print(f"Processing time:           {elapsed:.2f}s ({rate} docs/sec)")
    print(f"Saved chunks to:           {args.output}")
    print("=" * 60)

    return 0


if __name__ == "__main__":
    sys.exit(main())
