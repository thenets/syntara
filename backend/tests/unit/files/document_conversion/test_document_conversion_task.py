"""Tests for DocumentConversionTask.

This module tests the background task execution for document conversion
using FileManager for all FileMetadata operations.

The task is decoupled from invocation execution - it only handles file
conversion and updates FileMetadata status in the database via FileManager.
"""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from syntara.files.document_conversion.services.types import ConversionState
from syntara.files.document_conversion.tasks import (
    DocumentConversionTask,
    get_document_conversion_task,
)
from syntara.files.models import FileMetadata, FileStatus


class TestDocumentConversionTaskInit:
    """Test DocumentConversionTask initialization."""

    def test_init_with_default_factories(self) -> None:
        """Test initialization with default factories."""
        task = get_document_conversion_task()
        assert task.file_manager is not None
        assert task.service is not None
        assert task.session_factory is not None
        assert task.get_async_session_context is not None

    def test_init_with_custom_session_factory(self) -> None:
        """Test initialization with custom session factory."""

        async def custom_session_factory() -> AsyncGenerator[AsyncMock, None]:
            yield AsyncMock()

        task = get_document_conversion_task(session_factory=custom_session_factory)
        assert task.session_factory == custom_session_factory


class TestDocumentConversionTaskConvert:
    """Test DocumentConversionTask.convert() method."""

    @pytest.fixture
    def sample_file_id(self) -> UUID:
        """Sample file ID for testing."""
        return uuid4()

    @pytest.fixture
    def sample_file_metadata(self, sample_file_id: UUID) -> FileMetadata:
        """Sample FileMetadata for testing."""
        return FileMetadata(
            id=sample_file_id,
            filename="test.pdf",
            file_path=f"/uploads/orchestrator-{sample_file_id}-test.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            status=FileStatus.PENDING_CONVERSION,
        )

    @pytest.mark.asyncio
    async def test_convert_file_not_found(self, sample_file_id: UUID, mock_session_factory) -> None:
        """Test convert returns FAILED when file not found in database."""
        # Create mock file manager that returns None
        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=None)
        mock_file_manager.update_file_status = AsyncMock()

        with patch(
            "syntara.files.document_conversion.tasks.document_conversion_task.get_file_manager",
            return_value=mock_file_manager,
        ):
            task = DocumentConversionTask(
                file_manager_factory=lambda: mock_file_manager,
                session_factory=mock_session_factory,
            )

            result = await task.convert(sample_file_id)

            assert result == ConversionState.FAILED
            mock_file_manager.get_file_metadata.assert_called_once()

    @pytest.mark.asyncio
    async def test_convert_skips_already_converted(
        self, sample_file_id: UUID, sample_file_metadata: FileMetadata, mock_session_factory
    ) -> None:
        """Test convert returns SKIPPED when file is not pending conversion."""
        # Set status to already converted
        sample_file_metadata.status = FileStatus.CONVERTED

        # Create mock file manager
        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=sample_file_metadata)
        mock_file_manager.update_file_status = AsyncMock()

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=mock_session_factory,
        )

        result = await task.convert(sample_file_id)

        assert result == ConversionState.SKIPPED
        mock_file_manager.get_file_metadata.assert_called_once()
        # Should not attempt to update status since it was skipped
        mock_file_manager.update_file_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_convert_success(
        self, sample_file_id: UUID, sample_file_metadata: FileMetadata, mock_session_factory
    ) -> None:
        """Test successful file conversion."""
        # Create mock file manager
        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=sample_file_metadata)
        mock_file_manager.claim_file_for_conversion = AsyncMock(return_value=True)
        mock_file_manager.update_file_status = AsyncMock()

        # Create mock conversion service
        mock_service = MagicMock()
        mock_service.convert_file = AsyncMock(return_value=ConversionState.SUCCESS)

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=mock_session_factory,
        )
        task.service = mock_service

        result = await task.convert(sample_file_id)

        assert result == ConversionState.SUCCESS
        mock_file_manager.get_file_metadata.assert_called_once()
        mock_service.convert_file.assert_called_once()

    @pytest.mark.asyncio
    async def test_convert_handles_exception(
        self, sample_file_id: UUID, sample_file_metadata: FileMetadata, mock_session_factory
    ) -> None:
        """Test convert handles exceptions gracefully."""
        # Create mock file manager
        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=sample_file_metadata)
        mock_file_manager.claim_file_for_conversion = AsyncMock(return_value=True)
        mock_file_manager.update_file_status = AsyncMock()

        # Create mock conversion service that raises an exception
        mock_service = MagicMock()
        mock_service.convert_file = AsyncMock(side_effect=Exception("Conversion failed"))

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=mock_session_factory,
        )
        task.service = mock_service

        result = await task.convert(sample_file_id)

        assert result == ConversionState.FAILED
        # Should attempt to update status to FAILED
        mock_file_manager.update_file_status.assert_called()

    @pytest.mark.asyncio
    async def test_overlapping_attempts_write_terminal_status_once(
        self, sample_file_id: UUID, sample_file_metadata: FileMetadata, mock_session_factory
    ) -> None:
        """Overlapping conversion attempts of one file: the loser must skip.

        Two attempts of the same file can run concurrently (e.g. a retried
        background task). Only the attempt that claims the file may convert
        it and write the terminal status; the other skips, so the terminal
        status is never overwritten by a straggler.
        """
        mock_file_manager = MagicMock()

        def fresh_pending_read() -> FileMetadata:
            """Each attempt reads the file as pending, as happens when reads overlap."""
            return FileMetadata(
                id=sample_file_metadata.id,
                filename=sample_file_metadata.filename,
                file_path=sample_file_metadata.file_path,
                mime_type=sample_file_metadata.mime_type,
                size_bytes=sample_file_metadata.size_bytes,
                status=FileStatus.PENDING_CONVERSION,
            )

        # Both attempts read the file as pending; the claim decides.
        mock_file_manager.get_file_metadata = AsyncMock(side_effect=[fresh_pending_read(), fresh_pending_read()])
        mock_file_manager.claim_file_for_conversion = AsyncMock(side_effect=[True, False])
        mock_file_manager.update_file_status = AsyncMock()

        async def fake_convert_file(metadata: FileMetadata, status_updater=None) -> ConversionState:
            metadata.status = FileStatus.CONVERTED
            await status_updater(metadata)
            return ConversionState.SUCCESS

        mock_service = MagicMock()
        mock_service.convert_file = AsyncMock(side_effect=fake_convert_file)

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=mock_session_factory,
        )
        task.service = mock_service

        first = await task.convert(sample_file_id)
        second = await task.convert(sample_file_id)

        assert first == ConversionState.SUCCESS
        assert second == ConversionState.SKIPPED
        # Only the winning attempt may write the terminal status.
        assert mock_file_manager.update_file_status.call_count == 1
        assert mock_file_manager.update_file_status.call_args.kwargs["status"] == FileStatus.CONVERTED

    @pytest.mark.asyncio
    async def test_converted_file_keeps_pre_claim_state_for_service(
        self,
        sample_file_id: UUID,
        sample_file_metadata: FileMetadata,
    ) -> None:
        """The conversion service must receive the file as pending after the claim.

        The claim re-reads the file under a row lock and refreshes the
        cached copy held by the session it runs on, so it must run on a
        session separate from the read that produced the metadata passed
        to the conversion service. The service validates that its input
        is still in the pending state; if the claim's CONVERTING state
        leaked into that copy, every claimed file would be skipped and
        no conversion would ever run.
        """
        read_file = sample_file_metadata
        claim_copy = FileMetadata(
            id=read_file.id,
            filename=read_file.filename,
            file_path=read_file.file_path,
            mime_type=read_file.mime_type,
            size_bytes=read_file.size_bytes,
            status=FileStatus.PENDING_CONVERSION,
        )

        # Each session context holds its own cached copy of the file,
        # as a session's identity map would.
        cached_copies = [read_file, claim_copy]

        async def session_gen() -> AsyncGenerator[AsyncMock, None]:
            session = AsyncMock()
            session.get = AsyncMock(return_value=cached_copies.pop(0))
            yield session

        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=read_file)

        async def fake_claim(file_id: UUID, session: AsyncMock) -> bool:
            """Mimic the claim's locked re-read refreshing its session's copy."""
            cached = await session.get(FileMetadata, file_id)
            cached.status = FileStatus.CONVERTING
            return True

        mock_file_manager.claim_file_for_conversion = AsyncMock(side_effect=fake_claim)

        received: list[FileMetadata] = []

        async def fake_convert_file(metadata: FileMetadata, status_updater=None) -> ConversionState:
            received.append(metadata)
            return ConversionState.SUCCESS

        mock_service = MagicMock()
        mock_service.convert_file = AsyncMock(side_effect=fake_convert_file)

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=session_gen,
        )
        task.service = mock_service

        result = await task.convert(sample_file_id)

        assert result == ConversionState.SUCCESS
        assert len(received) == 1
        # The service validates the pre-claim state, so it must see the
        # file exactly as it was loaded, untouched by the claim.
        assert received[0] is read_file
        assert received[0].status == FileStatus.PENDING_CONVERSION
        # The claim did its job on its own session's copy.
        assert claim_copy.status == FileStatus.CONVERTING

    @pytest.mark.asyncio
    async def test_convert_with_uuid(self, sample_file_metadata: FileMetadata, mock_session_factory) -> None:
        """Test convert works with UUID file_id."""
        file_uuid = sample_file_metadata.id

        # Create mock file manager
        mock_file_manager = MagicMock()
        mock_file_manager.get_file_metadata = AsyncMock(return_value=sample_file_metadata)
        mock_file_manager.claim_file_for_conversion = AsyncMock(return_value=True)
        mock_file_manager.update_file_status = AsyncMock()

        # Create mock conversion service
        mock_service = MagicMock()
        mock_service.convert_file = AsyncMock(return_value=ConversionState.SUCCESS)

        task = DocumentConversionTask(
            file_manager_factory=lambda: mock_file_manager,
            session_factory=mock_session_factory,
        )
        task.service = mock_service

        result = await task.convert(file_uuid)

        assert result == ConversionState.SUCCESS


class TestGetDocumentConversionTask:
    """Test get_document_conversion_task factory function."""

    def test_returns_document_conversion_task(self) -> None:
        """Test factory returns DocumentConversionTask instance."""
        task = get_document_conversion_task()
        assert isinstance(task, DocumentConversionTask)

    def test_with_custom_session_factory(self) -> None:
        """Test factory with custom session factory."""

        async def custom_factory() -> AsyncGenerator[AsyncMock, None]:
            yield AsyncMock()

        task = get_document_conversion_task(session_factory=custom_factory)
        assert task.session_factory == custom_factory
