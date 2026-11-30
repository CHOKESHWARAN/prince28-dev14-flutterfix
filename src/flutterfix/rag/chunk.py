"""Document chunking service supporting both structure-aware and fixed-window strategies.

Requirements:
- Structure-aware chunking preserving Markdown headings, tables, and fenced code blocks.
- Fixed-window chunking with configurable size and overlap.
- Section breadcrumb / heading path inheritance.
- Token count calculation (~4 chars per token).
- Stable SHA-256 chunk hashing for deduplication.
- Parent chunk generation and hierarchical linking.
- Idempotent database storage.
"""

import hashlib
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
    page_no: int | None = None
    page_id: int | None = None
    sha256: str = ""
    parent_index: int | None = None
    parent_id: int | None = None
    strategy: str = "structure"
    is_parent: bool = False


def estimate_token_count(text: str) -> int:
    """Estimate token count (approx. 4 characters per token)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def compute_chunk_hash(text: str) -> str:
    """Compute stable SHA-256 fingerprint for chunk text."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def is_table_block(text: str) -> bool:
    """Determine if a text snippet represents a markdown table."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    starts_with_pipe = all(line.startswith("|") for line in lines)
    has_separator = any(re.match(r"^\|?\s*[-:]+[-| :]*\|?$", line) for line in lines)
    return starts_with_pipe and has_separator


def is_code_block(text: str) -> bool:
    """Determine if a text snippet is a self-contained fenced code block."""
    stripped = text.strip()
    return stripped.startswith("```") and stripped.endswith("```") and len(stripped) >= 6


def extract_headings_from_text(text: str) -> list[str]:
    """Extract Markdown section headings (# Heading, ## Subheading, etc.)."""
    headings: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if match:
            headings.append(match.group(2).strip())
    return headings


def update_heading_hierarchy(
    current_path: list[str], heading_line: str, base_depth: int = 0
) -> list[str]:
    """Update hierarchical heading breadcrumbs based on heading level (# = 1, ## = 2, etc.)."""
    match = re.match(r"^(#{1,6})\s+(.+)$", heading_line.strip())
    if not match:
        return current_path
    level = len(match.group(1))
    title = match.group(2).strip()

    base = current_path[:base_depth]
    local_part = current_path[base_depth:]
    truncated = local_part[: level - 1]
    truncated.append(title)
    return (base + truncated)[:8]


def split_text_recursive(
    text: str,
    chunk_size: int = 800,
    chunk_overlap: int = 150,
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


# ==============================================================================
# 1. Structure-Aware Chunking Strategy
# ==============================================================================


def split_into_structural_blocks(text: str) -> list[dict[str, str]]:
    """Parse text into structural units (headings, fenced code, tables, paragraphs)."""
    blocks: list[dict[str, str]] = []
    lines = text.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        # 1. Heading line
        if re.match(r"^#{1,6}\s+", line.strip()):
            blocks.append({"type": "heading", "text": line})
            i += 1
            continue

        # 2. Fenced code block
        if line.strip().startswith("```"):
            code_lines = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            blocks.append({"type": "code", "text": "\n".join(code_lines)})
            continue

        # 3. Markdown table
        if line.strip().startswith("|"):
            table_lines = [line]
            i += 1
            while i < n and lines[i].strip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            table_text = "\n".join(table_lines)
            if is_table_block(table_text):
                blocks.append({"type": "table", "text": table_text})
                continue
            # If not a table, treat accumulated lines as standard paragraph
            blocks.append({"type": "paragraph", "text": table_text})
            continue

        # 4. Empty line
        if not line.strip():
            i += 1
            continue

        # 5. Standard paragraph / list block
        para_lines = [line]
        i += 1
        while i < n:
            next_line = lines[i]
            if not next_line.strip():
                break
            if next_line.strip().startswith("```") or next_line.strip().startswith("#"):
                break
            if (
                next_line.strip().startswith("|")
                and i + 1 < n
                and lines[i + 1].strip().startswith("|")
            ):
                break
            para_lines.append(next_line)
            i += 1
        blocks.append({"type": "paragraph", "text": "\n".join(para_lines)})

    return blocks


def chunk_structure_aware(
    text: str,
    headings: list[str] | None = None,
    chunk_size: int = 800,
    chunk_overlap: int = 150,
    parent_size: int = 2400,
    page_no: int | None = None,
    page_id: int | None = None,
) -> list[ChunkData]:
    """Chunk text respecting Markdown structure: keeps tables and code blocks whole."""
    if not text or not text.strip():
        return []

    blocks = split_into_structural_blocks(text)
    if not blocks:
        return []

    chunks: list[ChunkData] = []
    parent_chunks: list[ChunkData] = []

    base_depth = len(headings) if headings else 0
    current_path: list[str] = list(headings) if headings else []
    current_pieces: list[str] = []
    current_len = 0
    current_headings: list[str] = list(current_path)

    # Tracking for parent sections
    parent_pieces: list[str] = []
    parent_headings: list[str] = list(current_path)
    parent_idx = 0

    def flush_chunk():
        nonlocal current_pieces, current_len, current_headings
        if not current_pieces:
            return
        content = "\n\n".join(current_pieces).strip()
        if content:
            local_headings = extract_headings_from_text(content)
            effective_headings = current_headings.copy()
            for h in local_headings:
                if h not in effective_headings:
                    effective_headings.append(h)

            c_data = ChunkData(
                chunk_index=len(chunks),
                text=content,
                headings=effective_headings[:8],
                token_count=estimate_token_count(content),
                page_no=page_no,
                page_id=page_id,
                sha256=compute_chunk_hash(content),
                parent_index=parent_idx,
                strategy="structure",
            )
            chunks.append(c_data)

        # Build overlap from the tail of current_pieces
        overlap_pieces: list[str] = []
        overlap_len = 0
        for piece in reversed(current_pieces):
            if overlap_len + len(piece) <= chunk_overlap:
                overlap_pieces.insert(0, piece)
                overlap_len += len(piece) + 2
            else:
                break
        current_pieces = overlap_pieces
        current_len = sum(len(p) for p in current_pieces) + (
            2 * (len(current_pieces) - 1) if current_pieces else 0
        )

    def flush_parent():
        nonlocal parent_pieces, parent_headings, parent_idx
        if not parent_pieces:
            return
        p_content = "\n\n".join(parent_pieces).strip()
        if p_content:
            p_chunk = ChunkData(
                chunk_index=parent_idx,
                text=p_content,
                headings=parent_headings.copy()[:8],
                token_count=estimate_token_count(p_content),
                page_no=page_no,
                page_id=page_id,
                sha256=compute_chunk_hash(p_content),
                strategy="structure",
                is_parent=True,
            )
            parent_chunks.append(p_chunk)
            parent_idx += 1
            parent_pieces = []

    for block in blocks:
        b_type = block["type"]
        b_text = block["text"]

        if b_type == "heading":
            current_path = update_heading_hierarchy(current_path, b_text, base_depth=base_depth)
            flush_chunk()
            current_headings = list(current_path)
            current_pieces.append(b_text)
            current_len = len(b_text) + 2
            parent_pieces.append(b_text)
            if b_text.startswith("# ") or b_text.startswith("## "):
                flush_parent()
                parent_headings = list(current_path)
            continue

        # Fenced code block or table: keep whole unless the block itself exceeds chunk_size
        if b_type in {"code", "table"}:
            if len(b_text) > chunk_size:
                # Oversized block: flush existing buffer, then split block lines recursively
                flush_chunk()
                sub_lines = b_text.splitlines()
                sub_buf: list[str] = []
                sub_len = 0
                for line in sub_lines:
                    if sub_len + len(line) + 1 > chunk_size and sub_buf:
                        sub_content = "\n".join(sub_buf).strip()
                        if sub_content:
                            chunks.append(
                                ChunkData(
                                    chunk_index=len(chunks),
                                    text=sub_content,
                                    headings=current_path.copy()[:8],
                                    token_count=estimate_token_count(sub_content),
                                    page_no=page_no,
                                    page_id=page_id,
                                    sha256=compute_chunk_hash(sub_content),
                                    parent_index=parent_idx,
                                    strategy="structure",
                                )
                            )
                        sub_buf = []
                        sub_len = 0
                    sub_buf.append(line)
                    sub_len += len(line) + 1
                if sub_buf:
                    current_pieces = ["\n".join(sub_buf)]
                    current_len = len(current_pieces[0])
                    current_headings = list(current_path)
            else:
                # Normal code/table block: keep whole
                if current_len + len(b_text) + 2 > chunk_size and current_pieces:
                    flush_chunk()
                    current_headings = list(current_path)
                current_pieces.append(b_text)
                current_len += len(b_text) + 2
                parent_pieces.append(b_text)
            continue

        # Standard paragraph block
        block_len = len(b_text)
        if block_len > chunk_size:
            flush_chunk()
            sub_chunks = split_text_recursive(b_text, chunk_size, chunk_overlap)
            for sub in sub_chunks[:-1]:
                sub_hd = current_headings.copy()
                for h in extract_headings_from_text(sub):
                    if h not in sub_hd:
                        sub_hd.append(h)
                chunks.append(
                    ChunkData(
                        chunk_index=len(chunks),
                        text=sub,
                        headings=sub_hd[:8],
                        token_count=estimate_token_count(sub),
                        page_no=page_no,
                        page_id=page_id,
                        sha256=compute_chunk_hash(sub),
                        parent_index=parent_idx,
                        strategy="structure",
                    )
                )
                parent_pieces.append(sub)
            if sub_chunks:
                last_sub = sub_chunks[-1]
                current_pieces = [last_sub]
                current_len = len(last_sub) + 2
                current_headings = list(current_path)
                parent_pieces.append(last_sub)
            continue

        if current_len + block_len + 2 > chunk_size and current_pieces:
            flush_chunk()
            current_headings = list(current_path)

        current_pieces.append(b_text)
        current_len += block_len + 2
        parent_pieces.append(b_text)

        if sum(len(p) for p in parent_pieces) >= parent_size:
            flush_parent()
            parent_headings = list(current_path)

    flush_chunk()
    flush_parent()

    # Re-index all chunks deterministically starting at 0
    for idx, c in enumerate(chunks):
        c.chunk_index = idx

    return chunks


# ==============================================================================
# 2. Fixed-Window Chunking Strategy
# ==============================================================================


def chunk_fixed_window(
    text: str,
    headings: list[str] | None = None,
    chunk_size: int = 800,
    chunk_overlap: int = 150,
    parent_size: int = 2400,
    page_no: int | None = None,
    page_id: int | None = None,
) -> list[ChunkData]:
    """Chunk text into uniform fixed windows with fixed overlap on word boundaries."""
    if not text or not text.strip():
        return []

    cleaned = text.strip()
    words = cleaned.split()
    if not words:
        return []

    active_headings = list(headings) if headings else []
    chunks: list[ChunkData] = []
    i = 0
    total_words = len(words)

    while i < total_words:
        # Build window up to chunk_size characters
        current_words: list[str] = []
        char_count = 0
        j = i
        while j < total_words:
            w_len = len(words[j]) + (1 if current_words else 0)
            if char_count + w_len > chunk_size and current_words:
                break
            current_words.append(words[j])
            char_count += w_len
            j += 1

        window_text = " ".join(current_words).strip()
        local_headings = extract_headings_from_text(window_text)
        combined_headings = list(active_headings)
        for h in local_headings:
            if h not in combined_headings:
                combined_headings.append(h)

        parent_idx = len(chunks) // max(1, parent_size // chunk_size)

        chunks.append(
            ChunkData(
                chunk_index=len(chunks),
                text=window_text,
                headings=combined_headings[:8],
                token_count=estimate_token_count(window_text),
                page_no=page_no,
                page_id=page_id,
                sha256=compute_chunk_hash(window_text),
                parent_index=parent_idx,
                strategy="fixed",
            )
        )

        if j >= total_words:
            break

        # Calculate step forward with overlap
        overlap_chars = 0
        back_step = 0
        for w in reversed(current_words):
            if overlap_chars + len(w) + 1 <= chunk_overlap:
                overlap_chars += len(w) + 1
                back_step += 1
            else:
                break

        # Advance pointer (guarantee forward progress of at least 1 word)
        step = max(1, len(current_words) - back_step)
        i += step

    return chunks


# ==============================================================================
# 3. Unified Dispatcher & Document/Pages Handlers
# ==============================================================================


def chunk_text(
    text: str,
    headings: list[str] | None = None,
    strategy: str = "structure",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    parent_size: int | None = None,
    page_no: int | None = None,
    page_id: int | None = None,
) -> list[ChunkData]:
    """Dispatch chunking to the configured strategy (structure or fixed)."""
    settings = get_settings()
    size = chunk_size or settings.chunk_size
    overlap = chunk_overlap or settings.chunk_overlap
    p_size = parent_size or settings.chunk_parent_size

    if strategy == "fixed":
        return chunk_fixed_window(
            text,
            headings=headings,
            chunk_size=size,
            chunk_overlap=overlap,
            parent_size=p_size,
            page_no=page_no,
            page_id=page_id,
        )
    return chunk_structure_aware(
        text,
        headings=headings,
        chunk_size=size,
        chunk_overlap=overlap,
        parent_size=p_size,
        page_no=page_no,
        page_id=page_id,
    )


def chunk_document_pages(
    pages: Sequence[Page],
    strategy: str = "structure",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    parent_size: int | None = None,
) -> list[ChunkData]:
    """Chunk all pages of a document, maintaining sequential index and page references."""
    settings = get_settings()
    size = chunk_size or settings.chunk_size
    overlap = chunk_overlap or settings.chunk_overlap
    p_size = parent_size or settings.chunk_parent_size

    all_chunks: list[ChunkData] = []
    global_index = 0

    for page in sorted(pages, key=lambda p: getattr(p, "page_no", getattr(p, "number", 1))):
        page_text = page.text.strip() if page.text else ""
        if not page_text:
            continue

        p_no = getattr(page, "page_no", getattr(page, "number", 1))
        p_id = getattr(page, "id", None)
        page_headings = list(page.headings) if page.headings else []
        page_chunks = chunk_text(
            page_text,
            headings=page_headings,
            strategy=strategy,
            chunk_size=size,
            chunk_overlap=overlap,
            parent_size=p_size,
            page_no=p_no,
            page_id=p_id,
        )

        for c in page_chunks:
            c.chunk_index = global_index
            c.page_no = p_no
            c.page_id = p_id
            c.strategy = strategy
            all_chunks.append(c)
            global_index += 1

    return all_chunks


# ==============================================================================
# 4. Database Persistence & Retrieval
# ==============================================================================


async def store_document_chunks(
    session: AsyncSession,
    document_id: int,
    chunks: Sequence[ChunkData],
    strategy: str = "structure",
) -> int:
    """Idempotently persist chunks for a document and strategy, replacing existing chunks."""
    # 1. Delete existing chunks for this document and strategy
    await session.execute(
        delete(Chunk).where(Chunk.document_id == document_id, Chunk.strategy == strategy)
    )

    if not chunks:
        await session.commit()
        return 0

    # 2. Insert new chunks
    db_chunks = [
        Chunk(
            document_id=document_id,
            page_id=c.page_id,
            page_no=c.page_no,
            parent_id=c.parent_id,
            strategy=c.strategy or strategy,
            chunk_index=c.chunk_index,
            text=c.text,
            headings=c.headings,
            token_count=c.token_count,
            sha256=c.sha256 or compute_chunk_hash(c.text),
        )
        for c in chunks
    ]
    session.add_all(db_chunks)
    await session.commit()
    return len(db_chunks)


async def get_document_chunks(
    session: AsyncSession,
    document_id: int,
    strategy: str | None = None,
) -> list[Chunk]:
    """Retrieve all chunks for a document ordered by chunk_index."""
    query = select(Chunk).where(Chunk.document_id == document_id)
    if strategy:
        query = query.where(Chunk.strategy == strategy)
    query = query.order_by(Chunk.chunk_index)
    return list((await session.scalars(query)).all())
