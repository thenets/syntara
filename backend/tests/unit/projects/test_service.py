"""Unit tests for ProjectService file storage cleanup."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from syntara.files.models import FileMetadata, FileStatus
from syntara.projects.service import ProjectService


def _service_with_files(files: list) -> tuple[ProjectService, AsyncMock]:
    """Build a ProjectService whose session yields the given FileMetadata rows."""
    result = MagicMock()
    result.all.return_value = files
    session = AsyncMock()
    session.exec = AsyncMock(return_value=result)
    return ProjectService(session, MagicMock()), session


def _file_metadata(file_id, project_id, *, converted_content_path=None) -> FileMetadata:
    return FileMetadata(
        id=file_id,
        filename="doc.pdf",
        mime_type="application/pdf",
        size_bytes=10,
        file_path=f"{file_id}-doc.pdf",
        converted_content_path=converted_content_path,
        status=FileStatus.CONVERTING,
        project_id=project_id,
    )


class TestProjectServiceCleanupFileStorage:
    """Storage cleanup when deleting a project's files."""

    @pytest.mark.asyncio
    async def test_cleanup_removes_recorded_paths_and_returns_file_ids(self) -> None:
        """Recorded storage paths are removed and the file ids are returned."""
        file_id = uuid4()
        project_id = uuid4()
        converted_key = f"orchestrator-{file_id}-content.md"
        metadata = _file_metadata(file_id, project_id, converted_content_path=converted_key)
        service, _session = _service_with_files([metadata])

        retriever = AsyncMock()
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            returned_ids = await service._cleanup_file_storage(project_id)

        assert returned_ids == [file_id]
        assert retriever.delete_file.await_count == 2
        retriever.delete_file.assert_any_call(f"{file_id}-doc.pdf")
        retriever.delete_file.assert_any_call(converted_key)

    @pytest.mark.asyncio
    async def test_cleanup_returns_file_ids_when_converted_content_unrecorded(self) -> None:
        """File ids are returned even when the row has no converted-content path."""
        file_id = uuid4()
        project_id = uuid4()
        metadata = _file_metadata(file_id, project_id, converted_content_path=None)
        service, _session = _service_with_files([metadata])

        retriever = AsyncMock()
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            returned_ids = await service._cleanup_file_storage(project_id)

        # The id-derived converted-content key is swept after the delete
        # transaction commits, not here: this sweep would run too early to
        # catch an object written by a conversion still in flight.
        retriever.delete_file.assert_any_call(f"{file_id}-doc.pdf")
        assert retriever.delete_file.await_count == 1
        assert returned_ids == [file_id]

    @pytest.mark.asyncio
    async def test_cleanup_without_files_returns_empty_list(self) -> None:
        """No files means no storage calls and no ids to sweep later."""
        project_id = uuid4()
        service, _session = _service_with_files([])

        retriever = AsyncMock()
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            returned_ids = await service._cleanup_file_storage(project_id)

        retriever.delete_file.assert_not_called()
        assert returned_ids == []


class TestProjectServiceConvertedContentSweep:
    """Post-commit removal of id-derived converted-content objects."""

    @pytest.mark.asyncio
    async def test_sweep_removes_id_derived_key_per_file(self) -> None:
        """The derived key of every removed file is deleted from storage."""
        file_id = uuid4()
        other_id = uuid4()
        project_id = uuid4()
        service, _session = _service_with_files([])

        retriever = AsyncMock()
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            await service._cleanup_converted_content_keys(project_id, [file_id, other_id])

        retriever.delete_file.assert_any_call(f"orchestrator-{file_id}-content.md")
        retriever.delete_file.assert_any_call(f"orchestrator-{other_id}-content.md")
        assert retriever.delete_file.await_count == 2

    @pytest.mark.asyncio
    async def test_sweep_with_no_files_is_noop(self) -> None:
        """An empty id list means nothing to sweep."""
        project_id = uuid4()
        service, _session = _service_with_files([])

        retriever = AsyncMock()
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            await service._cleanup_converted_content_keys(project_id, [])

        retriever.delete_file.assert_not_called()

    @pytest.mark.asyncio
    async def test_sweep_is_best_effort_per_file(self) -> None:
        """A failing key deletion is logged and the remaining keys are still swept."""
        file_id = uuid4()
        other_id = uuid4()
        project_id = uuid4()
        service, _session = _service_with_files([])

        retriever = AsyncMock()
        retriever.delete_file.side_effect = [OSError("storage unavailable"), None]
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            await service._cleanup_converted_content_keys(project_id, [file_id, other_id])

        assert retriever.delete_file.await_count == 2

    @pytest.mark.asyncio
    async def test_delete_project_sweeps_converted_content_after_commit(self) -> None:
        """The id-derived key is swept only after the delete transaction commits.

        A conversion finishing while the project delete is in flight can
        write its converted-content object at any point before the commit,
        and its record check still sees the file row in its own session
        until the commit, so a sweep run inside the transaction would miss
        such a late write and leave an orphaned object behind.
        """
        file_id = uuid4()
        project_id = uuid4()
        project = MagicMock(id=project_id, name="project", is_builtin=False, is_default=False)
        service, session = _service_with_files([])
        service.get_project = AsyncMock(return_value=project)
        service._check_no_active_executions = AsyncMock()
        service._check_credentials_not_referenced_by_integrations = AsyncMock()

        events: list[str] = []

        async def cascade(_project_id) -> list:
            # Simulate a conversion writing its object while the delete
            # transaction is still open: the in-transaction sweep already
            # ran and cannot catch this write.
            events.append("conversion-writes-object")
            return [file_id]

        service._cascade_cleanup_project_resources = cascade
        session.commit = AsyncMock(side_effect=lambda: events.append("commit"))

        retriever = AsyncMock()
        retriever.delete_file.side_effect = lambda path: events.append(f"delete:{path}")
        with patch("syntara.files.file_manager.FileManager") as file_manager_class:
            file_manager_class.return_value.get_retriever.return_value = retriever
            await service.delete_project(project_id)

        assert events == [
            "conversion-writes-object",
            "commit",
            f"delete:orchestrator-{file_id}-content.md",
        ]
