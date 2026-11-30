"""Unit tests for document chunking service."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from flutterfix.db.models import Chunk, Page
from flutterfix.rag.chunk import (
    ChunkData,
    chunk_document_pages,
    chunk_fixed_window,
    chunk_structure_aware,
    chunk_text,
    compute_chunk_hash,
    estimate_token_count,
    get_document_chunks,
    split_text_recursive,
    store_document_chunks,
)


def test_estimate_token_count():
    assert estimate_token_count("") == 0
    assert estimate_token_count("abcd") == 1
    assert estimate_token_count("a" * 100) == 25


def test_empty_document_handling():
    assert chunk_text("") == []
    assert chunk_text("   \n\t  ") == []
    assert chunk_document_pages([]) == []


def test_short_document_chunking():
    text = "Flutter is an open-source UI software development kit created by Google."
    chunks = chunk_text(text, chunk_size=800, chunk_overlap=150)
    assert len(chunks) == 1
    assert chunks[0].chunk_index == 0
    assert chunks[0].text == text
    assert chunks[0].token_count == max(1, len(text) // 4)


def test_long_document_chunking():
    paragraphs = [
        f"Paragraph {i}: Flutter 3.24 introduces extensive enhancements to Impeller."
        for i in range(30)
    ]
    long_text = "\n\n".join(paragraphs)
    chunks = chunk_text(long_text, chunk_size=400, chunk_overlap=50)

    assert len(chunks) > 1
    # Verify deterministic sequential indexing
    for idx, c in enumerate(chunks):
        assert c.chunk_index == idx
        assert len(c.text) > 0
        assert len(c.text) <= 600  # Allow some breathing room for non-splitting chunks


def test_chunk_overlap():
    text = (
        "Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho "
        "sigma tau upsilon phi chi psi omega. " * 10
    )
    chunks = chunk_text(text, chunk_size=150, chunk_overlap=40)
    assert len(chunks) >= 2

    # Verify that consecutive chunks share overlapping tokens/characters
    for i in range(len(chunks) - 1):
        c1 = chunks[i].text
        c2 = chunks[i + 1].text
        # Tail of c1 or head of c2 share words
        tail_c1 = c1[-30:].strip().split()
        assert any(w in c2 for w in tail_c1 if len(w) > 3)


def test_markdown_heading_preservation():
    text = """# Flutter Widgets Overview

Flutter widgets are built using a modern reactive framework.

## Layout Widgets

Layout widgets arrange child widgets on the screen.

### Flex and Column

Column displays its children in a vertical array.
"""
    chunks = chunk_text(text, headings=["Docs"], chunk_size=150, chunk_overlap=30)
    assert len(chunks) >= 2

    # Check headings inheritance
    for c in chunks:
        assert "Docs" in c.headings

    # The later chunks should contain extracted local headings
    all_headings = set()
    for c in chunks:
        all_headings.update(c.headings)
    assert "Layout Widgets" in all_headings or "Flex and Column" in all_headings


def test_code_block_preservation():
    code_block = """```dart
void main() {
  runApp(const MyApp());
}

class MyApp extends StatelessWidget {
  const MyApp({super.key});

  @override
  Widget build(BuildContext context) {
    return const MaterialApp(home: Scaffold());
  }
}
```"""
    text = (
        f"# App Entrypoint\n\nHere is how you start a Flutter app:\n\n{code_block}\n\n"
        "Notice the const constructor."
    )
    chunks = split_text_recursive(text, chunk_size=800, chunk_overlap=100)

    # Code block should remain intact in one of the chunks
    found_intact_code = any(code_block.strip() in c for c in chunks)
    assert found_intact_code, "Fenced code block should be preserved intact"


def test_deterministic_output():
    text = "Repeatable text for deterministic chunking verification across multiple calls. " * 8
    chunks_1 = chunk_text(text, chunk_size=200, chunk_overlap=40)
    chunks_2 = chunk_text(text, chunk_size=200, chunk_overlap=40)

    assert len(chunks_1) == len(chunks_2)
    for c1, c2 in zip(chunks_1, chunks_2, strict=True):
        assert c1.chunk_index == c2.chunk_index
        assert c1.text == c2.text
        assert c1.token_count == c2.token_count


def test_chunk_document_pages():
    p1 = Page(page_no=1, text="Page 1 introduction to Flutter architecture.", headings=["Intro"])
    p1.id = 101
    p2 = Page(
        page_no=2,
        text="Page 2 detailing stateful and stateless widgets.",
        headings=["Widgets"],
    )
    p2.id = 102

    chunks = chunk_document_pages([p1, p2], chunk_size=500, chunk_overlap=50)
    assert len(chunks) == 2
    assert chunks[0].page_id == 101
    assert chunks[0].chunk_index == 0
    assert "Intro" in chunks[0].headings

    assert chunks[1].page_id == 102
    assert chunks[1].chunk_index == 1
    assert "Widgets" in chunks[1].headings


@pytest.mark.asyncio
async def test_duplicate_prevention_store_document_chunks():
    session = AsyncMock()
    session.add_all = MagicMock()

    chunks = [
        ChunkData(chunk_index=0, text="First chunk", headings=["Intro"], token_count=2, page_id=1),
        ChunkData(chunk_index=1, text="Second chunk", headings=["Body"], token_count=2, page_id=1),
    ]

    count = await store_document_chunks(session, document_id=42, chunks=chunks)
    assert count == 2

    # Verify that a DELETE was executed on the document_id prior to inserting new chunks
    assert session.execute.call_count >= 1
    session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_get_document_chunks_with_strategy_filter():
    session = AsyncMock()
    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [
        Chunk(chunk_index=0, text="Chunk 0", strategy="structure"),
    ]
    session.scalars.return_value = mock_scalars

    res = await get_document_chunks(session, document_id=42, strategy="structure")
    assert len(res) == 1
    assert res[0].strategy == "structure"
    session.scalars.assert_awaited_once()


def test_fixed_window_chunking():
    text = "The Flutter framework provides declarative UI components with reactive state. " * 10
    chunks = chunk_fixed_window(text, chunk_size=250, chunk_overlap=50)

    assert len(chunks) >= 3
    for idx, c in enumerate(chunks):
        assert c.strategy == "fixed"
        assert c.chunk_index == idx
        assert len(c.text) <= 250
        assert c.sha256 == compute_chunk_hash(c.text)
        assert c.parent_index is not None


def test_structure_aware_table_kept_whole():
    table = """| Deprecated | Replacement | Since |
|---|---|---|
| FlatButton | TextButton | Flutter 2.0 |
| RaisedButton | ElevatedButton | Flutter 2.0 |
| OutlineButton | OutlinedButton | Flutter 2.0 |"""
    text = f"# Button Migrations\n\nHere is the migration table:\n\n{table}\n\nReview carefully."
    chunks = chunk_structure_aware(text, chunk_size=800, chunk_overlap=100)

    # Table must be whole in one chunk
    table_chunks = [c for c in chunks if table in c.text]
    assert len(table_chunks) == 1, "Markdown table must be kept whole within a single chunk"
    assert table_chunks[0].strategy == "structure"


def test_structure_aware_code_block_kept_whole():
    code = """```dart
Widget build(BuildContext context) {
  return ElevatedButton(
    onPressed: () => print('clicked'),
    child: const Text('Submit'),
  );
}
```"""
    text = f"## Widget Example\n\nBelow is the code:\n\n{code}\n\nCall this from main."
    chunks = chunk_structure_aware(text, chunk_size=600, chunk_overlap=100)

    code_chunks = [c for c in chunks if code in c.text]
    assert len(code_chunks) == 1, "Fenced code block must be kept whole within a single chunk"


def test_stable_hash_and_parent_chunking():
    text = "Section content for testing stable hash calculation and parent indexes."
    c1 = chunk_text(text, strategy="structure")[0]
    c2 = chunk_text(text, strategy="structure")[0]

    assert c1.sha256 == c2.sha256
    assert len(c1.sha256) == 64
    assert c1.sha256 == compute_chunk_hash(text)
    assert c1.parent_index is not None


def test_chunk_document_pages_with_both_strategies():
    p = Page(page_no=3, text="Page 3 text content for testing multi-strategy dispatch.")
    p.id = 301

    struct_chunks = chunk_document_pages([p], strategy="structure")
    fixed_chunks = chunk_document_pages([p], strategy="fixed")

    assert len(struct_chunks) >= 1
    assert struct_chunks[0].strategy == "structure"
    assert struct_chunks[0].page_no == 3
    assert struct_chunks[0].page_id == 301

    assert len(fixed_chunks) >= 1
    assert fixed_chunks[0].strategy == "fixed"
    assert fixed_chunks[0].page_no == 3
    assert fixed_chunks[0].page_id == 301
