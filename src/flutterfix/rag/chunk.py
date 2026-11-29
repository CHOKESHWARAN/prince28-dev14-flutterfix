"""Document chunking service with markdown, code block, and heading awareness."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from flutterfix.config import get_settings
from flutterfix.db.models import Chunk, Page


@dataclass
class ChunkData:
    """In-memory chunk representation before database persistence."""

    chunk_index: int
    text: str
    headings: list[str] = field(default_factory=list)
    token_count: int = 0
    page_id: int | None = None


def estimate_token_count(text: str) -> int:
    """Estimate token count (approx. 4 characters per token)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def extract_headings_from_text(text: str) -> list[str]:
    """Extract Markdown section headings (# Heading, ## Subheading, etc.)."""
    headings: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if match:
            headings.append(match.group(2).strip())
    return headings


def split_text_recursive(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
    separators: Sequence[str] | None = None,
) -> list[str]:
    """Split text recursively using a hierarchy of separators while preserving code blocks."""
    if not text or not text.strip():
        return []

    if len(text) <= chunk_size:
        return [text.strip()]

    if separators is None:
        separators = ["\n```", "\n## ", "\n### ", "\n#### ", "\n\n", "\n", ". ", " ", ""]

    separator = separators[-1]
    new_separators: Sequence[str] = []
    for i, sep in enumerate(separators):
        if sep == "":
            separator = ""
            break
        if sep in text:
            separator = sep
            new_separators = separators[i + 1 :]
            break

    splits = text.split(separator) if separator else list(text)

    # Recombine splits with overlap
    chunks: list[str] = []
    current_chunk: list[str] = []
    current_len = 0

    for split in splits:
        if not split:
            continue
        split_len = len(split) + (len(separator) if current_chunk else 0)

        if current_len + split_len > chunk_size and current_chunk:
            combined = (separator.join(current_chunk)).strip()
            if combined:
                chunks.append(combined)

            # Calculate overlap backwards
            overlap_chunk: list[str] = []
            overlap_len = 0
            for prev in reversed(current_chunk):
                p_len = len(prev) + len(separator)
                if overlap_len + p_len <= chunk_overlap:
                    overlap_chunk.insert(0, prev)
                    overlap_len += p_len
                else:
                    break

            current_chunk = overlap_chunk
            current_len = sum(len(c) for c in current_chunk) + (
                len(separator) * (len(current_chunk) - 1) if current_chunk else 0
            )

        if len(split) > chunk_size and new_separators:
            # Sub-split oversized chunk recursively
            sub_chunks = split_text_recursive(split, chunk_size, chunk_overlap, new_separators)
            for sub in sub_chunks:
                if sub.strip():
                    chunks.append(sub.strip())
            current_chunk = []
            current_len = 0
        else:
            current_chunk.append(split)
            current_len += len(split) + (len(separator) if len(current_chunk) > 1 else 0)

    if current_chunk:
        combined = (separator.join(current_chunk)).strip()
        if combined and (not chunks or chunks[-1] != combined):
            chunks.append(combined)

    return chunks


def chunk_text(
    text: str,
    headings: list[str] | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    page_id: int | None = None,
) -> list[ChunkData]:
    """Chunk a single text string into structured ChunkData items."""
    settings = get_settings()
    size = chunk_size or settings.chunk_size
    overlap = chunk_overlap or settings.chunk_overlap

    cleaned = text.strip() if text else ""
    if not cleaned:
        return []

    active_headings = list(headings) if headings else []
    raw_chunks = split_text_recursive(cleaned, chunk_size=size, chunk_overlap=overlap)

    result: list[ChunkData] = []
    for idx, raw in enumerate(raw_chunks):
        local_headings = extract_headings_from_text(raw)
        effective_headings = active_headings.copy()
        for h in local_headings:
            if h not in effective_headings:
                effective_headings.append(h)

        result.append(
            ChunkData(
                chunk_index=idx,
                text=raw,
                headings=effective_headings[:8],
                token_count=estimate_token_count(raw),
                page_id=page_id,
            )
        )

    return result


def chunk_document_pages(
    pages: Sequence[Page],
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[ChunkData]:
    """Chunk all pages of a document while preserving page mappings and headings."""
    settings = get_settings()
    size = chunk_size or settings.chunk_size
    overlap = chunk_overlap or settings.chunk_overlap

    all_chunks: list[ChunkData] = []
    global_index = 0

    for page in sorted(pages, key=lambda p: p.page_no):
        page_text = page.text.strip() if page.text else ""
        if not page_text:
            continue

        page_headings = list(page.headings) if page.headings else []
        page_chunks = split_text_recursive(page_text, chunk_size=size, chunk_overlap=overlap)

        for raw in page_chunks:
            local_headings = extract_headings_from_text(raw)
            effective_headings = list(page_headings)
            for h in local_headings:
                if h not in effective_headings:
                    effective_headings.append(h)

            all_chunks.append(
                ChunkData(
                    chunk_index=global_index,
                    text=raw,
                    headings=effective_headings[:8],
                    token_count=estimate_token_count(raw),
                    page_id=page.id,
                )
            )
            global_index += 1

    return all_chunks


async def store_document_chunks(
    session: AsyncSession,
    document_id: int,
    chunks: Sequence[ChunkData],
) -> int:
    """Idempotently persist chunks for a document, replacing existing chunks."""
    # 1. Delete existing chunks to prevent duplicates during re-processing
    await session.execute(delete(Chunk).where(Chunk.document_id == document_id))

    if not chunks:
        await session.commit()
        return 0

    # 2. Insert new chunks
    db_chunks = [
        Chunk(
            document_id=document_id,
            page_id=c.page_id,
            chunk_index=c.chunk_index,
            text=c.text,
            headings=c.headings,
            token_count=c.token_count,
        )
        for c in chunks
    ]
    session.add_all(db_chunks)
    await session.commit()
    return len(db_chunks)


async def get_document_chunks(session: AsyncSession, document_id: int) -> list[Chunk]:
    """Retrieve all chunks for a document ordered by chunk_index."""
    stmt = select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.chunk_index)
    return list((await session.scalars(stmt)).all())
