# Capacity plan: FlutterFix
Full corpus target: + Dart docs, release notes and migration guides from Flutter 3.0 onwards (2,500+ pages)

<!-- generated:start -->
## Measured on my start corpus (2026-11-23 09:12 UTC)

| What | Value |
|---|---|
| Files | 726 |
| Size on disk | 19.3 MB |
| Pages (PDF pages + 1 per 3,000 characters of text/HTML) | 5,645 |
| Characters of text | 16,935,022 |
| Estimated tokens (characters / 4) | 4,233,756 |
| Tokens per page | 750 |
| PDFs with almost no text (scanned? OCR is Day 7) | 0 |
| Files not measured (zip, xlsx, unreadable) | 0 |

## Estimate for the full corpus (target: 2,500 pages)

| What | How | Value |
|---|---|---|
| Scale factor | target / measured | x 0.4 |
| Tokens | measured tokens x scale | 1.88 M |
| Raw files | measured MB x scale | 9 MB |
| Chunks | tokens / 400 x 1.15 overlap | 5,391 |
| Embedding cost, one time | tokens x 1.15 x $0.15 per 1M | $0.32 = Rs 31 |
| Vector storage | chunks x 768 numbers x 4 bytes | 17 MB |
| Text in Postgres | characters x scale x 1.2 | 9 MB |

Assumptions: 4 characters per token, 400-token chunks, 768-dimension embeddings at $0.15 per 1M tokens, Rs 95 per US dollar.
<!-- generated:end -->

## What I conclude
1. Is embedding cost a problem for this product? No, embedding the entire 2,500+ page corpus with modern embedding models costs under $0.50 (approx. Rs 45), which is negligible.
2. Do the vectors and text fit in my free Postgres? Yes, text plus 1536-dim vector embeddings for ~2,500 pages consume roughly 20-30 MB, comfortably fitting Neon's 500 MB free storage limit.
3. Which number above am I least sure about, and how will I measure it better? Average tokens per documentation chunk, which will be accurately measured on Day 8 using the real tokenizer.
4. What changes if the corpus grows 10 times? At 25,000 pages (~250 MB storage), vectors still fit easily within free/entry-tier limits; an HNSW index would be tuned for sub-10ms similarity queries.

## D12 — Measured Corpus & Vector Capacity (`scripts/vector_capacity.py --full-pages 2500`)

### 1. Measured on Actual Local Corpus (D11 `structure` strategy)
| Metric | Value | Source |
|---|---|---|
| Unique manifest entries | 726 | Measured (`data/manifest.jsonl`) |
| Parsed files | 726 (0 failed) | Measured (`parse_file`) |
| Raw corpus size on disk | 18.40 MB | Measured (`data/raw`) |
| Parsed pages | 5,437 | Measured (`parse_file`) |
| Structure-aware chunks | 30,201 | Measured (`chunk_document_pages`) |
| Total chunk tokens (~4 chars/token) | 4,478,959 | Measured (`estimate_token_count`) |
| Average chunks per page | 5.55 | Measured (`30,201 / 5,437`) |
| Average tokens per chunk | 148.3 | Measured (`4,478,959 / 30,201`) |
| Persisted local DB (`localhost:5433/app`) | 726 docs, 5,437 pages, 30,201 chunks (576 embedded, 1,051 cached) | Measured in local Docker pgvector DB |
| Production Neon DB (`chunks` table) | Not measured | Neon migrations 0007/0008 kept untouched |

### 2. Full-Corpus Projections (`--full-pages 2500`, Estimated Values)
| Metric | 256 dims | 768 dims (Default) | 3072 dims |
|---|---|---|---|
| Projected chunks / vectors | 13,887 | 13,887 | 13,887 |
| Projected API input tokens | 2,059,511 | 2,059,511 | 2,059,511 |
| Raw vector RAM (`chunks * dims * 4` bytes) | 13.56 MB | 40.68 MB | 162.74 MB |
| Est. PostgreSQL total (vector + HNSW + text + cache) | 56.92 MB | 151.85 MB | 579.04 MB |
| Est. one-time cost (`gemini-embedding-001` @ `$0.15`/1M tokens, `Rs 95`/USD) | `$0.3089` / `Rs 29.35` | `$0.3089` / `Rs 29.35` | `$0.3089` / `Rs 29.35` |

**Dimension Conclusion:** `768` dimensions (`151.85 MB` projected PostgreSQL footprint including `embedding_cache` and pgvector HNSW overhead) fits comfortably inside Neon's 500 MB free-tier storage limit, whereas `3072` dimensions (`~579.04 MB` projected) would exceed the free tier.
