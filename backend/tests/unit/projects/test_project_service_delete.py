"""Unit tests for ProjectService.delete_project cleanup ordering.

Deleting a project removes rows from the database and content from external
systems (object storage, Temporal schedules). These tests pin the invariant
that external content is only touched after the database transaction commits,
so a failed delete leaves the project and its downloadable files intact.
"""

from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.authz.models.project import Project
from syntara.core.models import User
from syntara.projects.service import ProjectService


def _make_exec(
    project: Project,
    workflows: list[Any],
    files: list[Any],
    statements: list[str],
) -> Any:  # noqa: ANN401
    """Build a ``session.exec`` side effect answering the cascade queries.

    Bulk DELETE/UPDATE statements are recorded into *statements* and return an
    unused result. SELECTs are answered by table name: row-lock queries return
    the matching rows, count queries return zero, and the metadata queries used
    for external cleanup return the given workflows/files.
    """

    async def _exec(statement: Any = None, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        text = str(statement).lower()
        statements.append(text)
        result = Mock()
        if text.lstrip().startswith("select"):
            if "for update" in text:
                # Row locks: the project row and the project's workflow rows.
                if "from workflows" in text:
                    result.all.return_value = list(workflows)
                else:
                    result.first.return_value = project
                    result.all.return_value = [project]
            elif "count(*)" in text:
                # Active-execution and credential-in-use checks.
                result.one.return_value = 0
            elif "from file_metadata" in text:
                result.all.return_value = list(files)
            elif "from workflows" in text:
                result.all.return_value = [w.id for w in workflows]
            elif "secret_id" in text:
                result.all.return_value = []
            else:
                result.first.return_value = project
                result.all.return_value = [project]
        return result

    return _exec


def _make_service(
    *,
    workflows: list[Any] | None = None,
    files: list[Any] | None = None,
    commit_side_effect: Any = None,  # noqa: ANN401
    calls: list[str] | None = None,
    statements: list[str] | None = None,
) -> tuple[ProjectService, AsyncSession, Project]:
    """Build a ProjectService over a fully mocked session.

    Returns the service, the mock session and the project it will delete.
    *calls* records ordered events ("commit", "delete_file:<path>",
    "trigger:<workflow id>") when provided.
    """
    project = Project(name="doomed", description=None, labels={})
    session = Mock(spec=AsyncSession)
    session.exec = AsyncMock(
        side_effect=_make_exec(
            project=project,
            workflows=workflows or [],
            files=files or [],
            statements=statements if statements is not None else [],
        )
    )
    session.scalar = AsyncMock(return_value=0)
    session.delete = AsyncMock()
    if commit_side_effect is not None:
        session.commit = AsyncMock(side_effect=commit_side_effect)
    elif calls is not None:
        session.commit = AsyncMock(side_effect=lambda: calls.append("commit"))
    else:
        session.commit = AsyncMock()
    session.refresh = AsyncMock()

    service = ProjectService(session=session, user=Mock(spec=User))
    return service, session, project


def _make_file(file_path: str, converted_content_path: str | None = None) -> Any:  # noqa: ANN401
    file = Mock()
    file.id = uuid4()
    file.file_path = file_path
    file.converted_content_path = converted_content_path
    return file


class TestDeleteProjectExternalCleanup:
    """Tests for external cleanup ordering during project deletion."""

    async def test_failed_delete_keeps_stored_file_content(self) -> None:
        """A commit failure must not delete storage objects or Temporal schedules.

        If the transaction rolls back, the project and its file metadata rows
        survive, so the stored content must survive with them.
        """
        calls: list[str] = []
        workflow = Mock()
        workflow.id = uuid4()
        file = _make_file("orchestrator-a-report.txt", converted_content_path="orchestrator-a-report.md")
        commit_error = IntegrityError("DELETE FROM projects", None, Exception("foreign key violation"))

        async def _fail_commit() -> None:
            raise commit_error

        service, _session, project = _make_service(
            workflows=[workflow],
            files=[file],
            commit_side_effect=_fail_commit,
            calls=calls,
        )

        with (
            patch("syntara.projects.service.delete_execution_plane_work_items", new_callable=AsyncMock) as ep_delete,
            patch("syntara.files.file_manager.FileManager") as file_manager_cls,
            patch(
                "syntara.workflows.services.scheduled_trigger_service.ScheduledTriggerService"
            ) as trigger_service_cls,
        ):
            retriever = file_manager_cls.return_value.get_retriever.return_value
            retriever.delete_file = AsyncMock(side_effect=lambda path: calls.append(f"delete_file:{path}"))
            trigger_service = trigger_service_cls.return_value
            trigger_service.delete_triggers_for_workflow = AsyncMock(
                side_effect=lambda wf_id: calls.append(f"trigger:{wf_id}")
            )

            with pytest.raises(IntegrityError):
                await service.delete_project(project.id)

            assert not any(c.startswith("delete_file:") for c in calls), (
                "stored file content was removed even though the delete rolled back"
            )
            assert not any(c.startswith("trigger:") for c in calls), (
                "Temporal schedules were removed even though the delete rolled back"
            )
            ep_delete.assert_awaited_once()

    async def test_external_cleanup_runs_after_commit(self) -> None:
        """Storage objects and Temporal schedules are removed only after the commit succeeds."""
        calls: list[str] = []
        workflow = Mock()
        workflow.id = uuid4()
        file = _make_file("orchestrator-a-report.txt", converted_content_path="orchestrator-a-report.md")
        service, _session, project = _make_service(workflows=[workflow], files=[file], calls=calls)

        with (
            patch("syntara.projects.service.delete_execution_plane_work_items", new_callable=AsyncMock),
            patch("syntara.files.file_manager.FileManager") as file_manager_cls,
            patch(
                "syntara.workflows.services.scheduled_trigger_service.ScheduledTriggerService"
            ) as trigger_service_cls,
        ):
            retriever = file_manager_cls.return_value.get_retriever.return_value
            retriever.delete_file = AsyncMock(side_effect=lambda path: calls.append(f"delete_file:{path}"))
            trigger_service = trigger_service_cls.return_value
            trigger_service.delete_triggers_for_workflow = AsyncMock(
                side_effect=lambda wf_id: calls.append(f"trigger:{wf_id}")
            )

            await service.delete_project(project.id)

        assert "commit" in calls
        commit_index = calls.index("commit")
        assert calls.index(f"trigger:{workflow.id}") > commit_index
        assert calls.index(f"delete_file:{file.file_path}") > commit_index
        assert calls.index(f"delete_file:{file.converted_content_path}") > commit_index

    async def test_delete_locks_project_row_before_cascade(self) -> None:
        """The delete locks the project row so concurrent creates cannot race the commit.

        Concurrent inserts of project-scoped rows hold a key-share lock on the
        project row; taking it FOR UPDATE before the cascade keeps new rows out
        until the transaction finishes, so the commit cannot hit a foreign key
        violation from a row inserted after the cascade deletes ran.
        """
        statements: list[str] = []
        service, _session, project = _make_service(statements=statements)

        with (
            patch("syntara.projects.service.delete_execution_plane_work_items", new_callable=AsyncMock),
            patch("syntara.files.file_manager.FileManager"),
            patch("syntara.workflows.services.scheduled_trigger_service.ScheduledTriggerService"),
        ):
            await service.delete_project(project.id)

        lock_statements = [(i, s) for i, s in enumerate(statements) if "for update" in s and "from projects" in s]
        assert lock_statements, "project row was not locked FOR UPDATE before the cascade deletes"
        first_delete = next((i for i, s in enumerate(statements) if s.lstrip().startswith("delete")), None)
        assert first_delete is not None
        assert lock_statements[0][0] < first_delete
