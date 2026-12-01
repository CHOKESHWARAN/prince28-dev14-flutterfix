"""Unit tests for background worker ingestion tasks (Step 6)."""

import hashlib
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from flutterfix.config import Settings
from flutterfix.db.models import Document, IngestItem
from flutterfix.workers.ingest import (
    process_ingest_item,
    resolve_download_url,
    resolve_github_raw_url,
    retrieve_file,
)


def test_resolve_github_raw_url():
    web_url = (
        "https://github.com/flutter/website/blob/HEAD/sites/docs/src/content/ui/widgets/index.md"
    )
    commit = "e6b465b615d34533d91174ffb76d1b3b765a625b"
    raw_url = resolve_github_raw_url(web_url, commit)
    expected = (
        "https://raw.githubusercontent.com/flutter/website/"
        f"{commit}/sites/docs/src/content/ui/widgets/index.md"
    )
    assert raw_url == expected


def test_resolve_download_url_git_and_http():
    # Git source with commit
    git_record = {
        "url": "https://github.com/flutter/website/blob/HEAD/test.md",
        "commit": "abc1234",
    }
    assert (
        resolve_download_url(git_record)
        == "https://raw.githubusercontent.com/flutter/website/abc1234/test.md"
    )

    # Standard HTTP source
    http_record = {"url": "https://docs.flutter.dev/ui"}
    assert resolve_download_url(http_record) == "https://docs.flutter.dev/ui"


@pytest.mark.asyncio
async def test_retrieve_file_from_local_disk():
    with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as f:
        content = b"<html>Test local content</html>"
        f.write(content)
        temp_path = Path(f.name)

    sha = hashlib.sha256(content).hexdigest()
    record = {"path": str(temp_path), "sha256": sha}

    try:
        path, is_temp = await retrieve_file(record)
        assert path == temp_path
        assert is_temp is False
        assert path.read_bytes() == content
    finally:
        temp_path.unlink()


@pytest.mark.asyncio
async def test_retrieve_file_sha_mismatch_raises_error():
    with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as f:
        f.write(b"content")
        temp_path = Path(f.name)

    # Fake expected SHA
    record = {"path": str(temp_path), "sha256": "wrong_sha256"}
    try:
        # Local file SHA doesn't match, so it falls back to remote URL which also fails or errors
        with pytest.raises((ValueError, httpx.HTTPError)):
            await retrieve_file(record)
    finally:
        temp_path.unlink()


@pytest.mark.asyncio
async def test_retrieve_file_remote_download():
    content = b"Remote downloaded markdown"
    sha = hashlib.sha256(content).hexdigest()
    record = {
        "url": "https://raw.githubusercontent.com/flutter/website/abc/test.md",
        "path": "non_existent_local.md",
        "sha256": sha,
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = content
    mock_resp.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp

    path, is_temp = await retrieve_file(record, http_client=mock_client)
    assert is_temp is True
    assert path.read_bytes() == content
    path.unlink()


@pytest.mark.asyncio
async def test_process_ingest_item_idempotent_skip():
    # If Document already exists in DB, item should be marked skipped
    session = AsyncMock()
    mock_item = IngestItem(
        id=1,
        job_id="job1",
        record={"sha256": "f4571b83da2473b58087cbe6d31ebb5e8fd31ded197817cfabef490434167322"},
        status="queued",
        attempts=0,
    )
    session.get.return_value = mock_item

    mock_existing_doc = Document(
        external_id="f-f4571b83da2473b58087", pages=[MagicMock(), MagicMock()]
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_existing_doc
    session.execute.return_value = mock_result

    ctx = {
        "sessionmaker": MagicMock(return_value=session),
        "settings": Settings(app_env="ci"),
    }
    # Set context manager behavior on sessionmaker()
    session.__aenter__.return_value = session

    res = await process_ingest_item(ctx, item_id=1)
    assert res["status"] == "skipped"
    assert mock_item.status == "skipped"
    assert mock_item.pages == 2


@pytest.mark.asyncio
async def test_process_ingest_item_creates_chunks_and_refreshes_metadata(monkeypatch):
    session = AsyncMock()
    mock_item = IngestItem(
        id=2,
        job_id="job2",
        record={"sha256": "abc123456789", "url": "https://docs.flutter.dev/test"},
        status="queued",
        attempts=0,
    )
    session.get.return_value = mock_item

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None  # Document does not exist yet
    session.execute.return_value = mock_result

    # Mock retrieve_file and parse_file
    mock_temp = Path("temp_test.md")
    monkeypatch.setattr(
        "flutterfix.workers.ingest.retrieve_file",
        AsyncMock(return_value=(mock_temp, False)),
    )

    from flutterfix.ingest.parse import ParsedDoc, ParsedPage

    parsed_doc = ParsedDoc(
        parser="marko",
        kind="md",
        title="Test Doc",
        pages=[ParsedPage(1, "# Heading\n\nSome body text for chunking.", ["Heading"])],
    )
    monkeypatch.setattr("flutterfix.workers.ingest.parse_file", MagicMock(return_value=parsed_doc))

    from flutterfix.db.models import Page

    saved_doc = Document(
        id=10,
        external_id="f-abc123456789",
        title="Test Doc",
        pages=[
            Page(page_no=1, text="# Heading\n\nSome body text for chunking.", headings=["Heading"])
        ],
        metadata_={"source": "test"},
    )
    saved_doc.pages[0].id = 20

    monkeypatch.setattr(
        "flutterfix.workers.ingest.save_document",
        AsyncMock(return_value=saved_doc),
    )

    mock_store_chunks = AsyncMock(return_value=1)
    monkeypatch.setattr("flutterfix.workers.ingest.store_document_chunks", mock_store_chunks)

    ctx = {
        "sessionmaker": MagicMock(return_value=session),
        "settings": Settings(app_env="ci", chunk_strategy="structure"),
    }
    session.__aenter__.return_value = session

    res = await process_ingest_item(ctx, item_id=2)
    assert res["status"] == "done"
    assert mock_item.status == "done"
    mock_store_chunks.assert_awaited_once()
    assert saved_doc.metadata_["chunk_count"] == 1
    assert saved_doc.metadata_["chunk_strategy"] == "structure"


@pytest.mark.asyncio
async def test_process_ingest_item_embeds_and_recovers_safely(monkeypatch):
    from flutterfix.rag.embed import EmbedStats, FakeEmbedder

    session = AsyncMock()
    mock_item = IngestItem(
        id=3,
        job_id="job3",
        record={"sha256": "deadbeef1234", "url": "https://docs.flutter.dev/backfill"},
        status="queued",
        attempts=0,
    )
    session.get.return_value = mock_item

    existing_doc = Document(
        id=55,
        external_id="f-deadbeef1234",
        pages=[MagicMock()],
    )
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = existing_doc
    session.execute.return_value = mock_result

    monkeypatch.setattr(
        "flutterfix.workers.ingest.count_chunk_embedding_stats",
        AsyncMock(return_value={"total": 2, "embedded": 0, "missing": 2}),
    )
    monkeypatch.setattr(
        "flutterfix.workers.ingest.embed_chunks",
        AsyncMock(return_value=EmbedStats(total_chunks=2, embedded=2, remaining=0)),
    )

    ctx = {
        "sessionmaker": MagicMock(return_value=session),
        "settings": Settings(app_env="ci"),
        "embedder": FakeEmbedder(),
    }
    session.__aenter__.return_value = session

    res = await process_ingest_item(ctx, item_id=3)
    assert res["status"] == "skipped"
    assert res["embeddings_repaired"] == 2

    # Failure in embed_chunks must NOT turn ingestion into a permanent failure
    monkeypatch.setattr(
        "flutterfix.workers.ingest.embed_chunks",
        AsyncMock(side_effect=RuntimeError("transient embedding outage")),
    )
    mock_item.status = "queued"
    res2 = await process_ingest_item(ctx, item_id=3)
    assert res2["status"] == "skipped"
    assert "embeddings_repaired" not in res2
