from datetime import date

from flutterfix.db.models import NAMING_CONVENTION, Base, Chunk, Document, EmbeddingCache, Page


def test_naming_convention():
    assert "ix" in NAMING_CONVENTION
    assert "uq" in NAMING_CONVENTION
    assert Base.metadata.naming_convention["pk"] == "pk_%(table_name)s"


def test_document_model_fields_and_properties():
    doc = Document(
        external_id="doc-123",
        title="Flutter Migration Guide",
        source_url="https://docs.flutter.dev/release/breaking-changes",
        licence="CC-BY-4.0",
        doc_type="guide",
        published_on=date(2024, 1, 15),
        sha256="abc123sha256",
        metadata_={"category": "core", "flutter_version": "3.19"},
    )

    assert doc.external_id == "doc-123"
    assert doc.title == "Flutter Migration Guide"
    assert doc.source_url == "https://docs.flutter.dev/release/breaking-changes"
    assert doc.licence == "CC-BY-4.0"
    assert doc.license == "CC-BY-4.0"
    assert doc.doc_type == "guide"
    assert doc.published_on == date(2024, 1, 15)
    assert doc.sha256 == "abc123sha256"
    assert doc.metadata_["category"] == "core"

    # Test setter alias
    doc.license = "Apache-2.0"
    assert doc.licence == "Apache-2.0"
    assert doc.license == "Apache-2.0"


def test_page_model_and_relationship():
    doc = Document(
        external_id="doc-456",
        title="Widget Guide",
        source_url="https://docs.flutter.dev/widgets",
        licence="CC-BY-4.0",
        doc_type="widget",
        sha256="xyz456sha256",
        metadata_={"category": "widget"},
    )
    page = Page(page_no=1, text="Page 1 body content")
    doc.pages.append(page)

    assert len(doc.pages) == 1
    assert page.page_no == 1
    assert page.text == "Page 1 body content"
    assert page.content == "Page 1 body content"
    assert page.document == doc
    assert page.url == "https://docs.flutter.dev/widgets"
    assert page.title == "Widget Guide"

    # Test content setter
    page.content = "Updated content"
    assert page.text == "Updated content"


def test_chunk_model_fields_and_relationships():
    doc = Document(
        external_id="doc-789",
        title="Layout Guide",
        sha256="layout123",
    )
    page = Page(page_no=1, text="Page 1 layout overview")
    doc.pages.append(page)

    parent_chunk = Chunk(
        chunk_index=0,
        text="Parent section text",
        headings=["Layout"],
        token_count=10,
        strategy="structure",
        sha256="parent_sha256",
    )
    chunk = Chunk(
        chunk_index=1,
        page_no=1,
        text="Chunk 0 text covering layout widgets",
        headings=["Layout", "Row"],
        token_count=7,
        strategy="structure",
        sha256="child_sha256",
        parent=parent_chunk,
    )
    doc.chunks.append(parent_chunk)
    doc.chunks.append(chunk)
    page.chunks.append(chunk)

    assert len(doc.chunks) == 2
    assert chunk.document == doc
    assert chunk.page == page
    assert chunk.page_no == 1
    assert chunk.strategy == "structure"
    assert chunk.sha256 == "child_sha256"
    assert chunk.parent == parent_chunk
    assert parent_chunk.children == [chunk]
    assert chunk.chunk_index == 1
    assert chunk.text == "Chunk 0 text covering layout widgets"
    assert chunk.headings == ["Layout", "Row"]
    assert chunk.token_count == 7
    assert chunk.embedding is None


def test_embedding_cache_model_composite_pk():
    pk_cols = [col.name for col in EmbeddingCache.__table__.primary_key.columns]
    assert pk_cols == ["sha256", "model", "dims"]
    entry = EmbeddingCache(
        sha256="abc123",
        model="gemini-embedding-001",
        dims=768,
        vector=[0.1] * 768,
    )
    assert entry.dims == 768
    assert len(entry.vector) == 768
