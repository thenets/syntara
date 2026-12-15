"""Unit tests for the upload endpoint's persistence-failure cleanup.

When the database commit after a successful storage write fails, the
endpoint must remove the already-written storage objects instead of
leaving them orphaned.
"""

import io
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import UploadFile
from sqlalchemy.exc import IntegrityError

from syntara.files.file_manager import FileManager
from syntara.files.router import UploadFilesBody, upload_files

_PDF_CONTENT = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"


async def _consuming_save(
    stream: AsyncGenerator[bytes],
    path: str,
) -> tuple[str, int]:
    """Mock retriever save that consumes the stream and reports bytes written."""
    total = 0
    async for chunk in stream:
        total += len(chunk)
    return path, total


def _make_upload_file(filename: str, content: bytes) -> UploadFile:
    """Create an UploadFile backed by an in-memory buffer."""
    return UploadFile(file=io.BytesIO(content), filename=filename, size=len(content))


def _make_file_manager() -> tuple[FileManager, AsyncMock]:
    """Build a FileManager whose S3 retriever is an AsyncMock."""
    file_manager = FileManager()
    mock_retriever = AsyncMock()
    mock_retriever.save_file_stream = AsyncMock(side_effect=_consuming_save)
    mock_retriever.delete_file = AsyncMock()
    file_manager._retriever = mock_retriever
    return file_manager, mock_retriever


def _make_db(commit_side_effect: object = None) -> Mock:
    """Build a mock AsyncSession with a sync add and an async commit."""
    mock_db = Mock()
    mock_db.add = Mock()
    mock_db.commit = AsyncMock(side_effect=commit_side_effect)
    mock_db.refresh = AsyncMock()
    return mock_db


class TestUploadFilesCommitFailure:
    """Storage objects written before a failed commit must be deleted."""

    @pytest.mark.asyncio
    async def test_commit_failure_deletes_stored_objects(self) -> None:
        """A failed commit removes every object saved for the request."""
        file_manager, mock_retriever = _make_file_manager()
        mock_db = _make_db(
            commit_side_effect=IntegrityError(
                "INSERT INTO file_metadata ...",
                {},
                RuntimeError("project row disappeared"),
            )
        )
        body = UploadFilesBody(files=[_make_upload_file("test.pdf", _PDF_CONTENT)], project_id=uuid4())

        with pytest.raises(IntegrityError):
            await upload_files(
                db=mock_db,
                file_manager=file_manager,
                current_user=Mock(),
                body=body,
                temporal_service=None,
            )

        mock_retriever.save_file_stream.assert_awaited_once()
        saved_path = mock_retriever.save_file_stream.await_args.args[1]
        mock_retriever.delete_file.assert_awaited_once_with(saved_path)

    @pytest.mark.asyncio
    async def test_commit_failure_deletes_all_stored_objects(self) -> None:
        """Every object from a multi-file upload is removed on commit failure."""
        file_manager, mock_retriever = _make_file_manager()
        mock_db = _make_db(
            commit_side_effect=IntegrityError(
                "INSERT INTO file_metadata ...",
                {},
                RuntimeError("project row disappeared"),
            )
        )
        body = UploadFilesBody(
            files=[
                _make_upload_file("first.pdf", _PDF_CONTENT),
                _make_upload_file("second.pdf", _PDF_CONTENT),
            ],
            project_id=uuid4(),
        )

        with pytest.raises(IntegrityError):
            await upload_files(
                db=mock_db,
                file_manager=file_manager,
                current_user=Mock(),
                body=body,
                temporal_service=None,
            )

        saved_paths = {call.args[1] for call in mock_retriever.save_file_stream.await_args_list}
        assert len(saved_paths) == 2
        deleted_paths = {call.args[0] for call in mock_retriever.delete_file.await_args_list}
        assert deleted_paths == saved_paths

    @pytest.mark.asyncio
    async def test_successful_upload_keeps_stored_objects(self) -> None:
        """A successful commit leaves the stored objects in place."""
        file_manager, mock_retriever = _make_file_manager()
        mock_db = _make_db()
        body = UploadFilesBody(files=[_make_upload_file("test.pdf", _PDF_CONTENT)], project_id=uuid4())

        response = await upload_files(
            db=mock_db,
            file_manager=file_manager,
            current_user=Mock(),
            body=body,
            temporal_service=None,
        )

        assert len(response.file_ids) == 1
        mock_retriever.delete_file.assert_not_awaited()
