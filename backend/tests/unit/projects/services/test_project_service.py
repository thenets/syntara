"""Unit tests for project deletion guards around builtin workflow runs.

Builtin workflows record their execution rows under the built-in project even
when they act on another project's invocations or uploaded files. Deleting a
user project must refuse while such a run is still active, and its cascade
must remove the linked execution rows. These tests drive ProjectService with
a session double that answers its queries from canned counters, so the
service's SQL — not a live database — is what is under test. Rendering every
statement for the PostgreSQL dialect also proves the new criteria compile.
"""

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from syntara.authz.exceptions import ProjectHasActiveExecutionsError
from syntara.authz.models.project import Project
from syntara.core.models import User
from syntara.projects.service import ProjectService

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ClauseElement
    from sqlmodel.ext.asyncio.session import AsyncSession


def _render(statement: "ClauseElement") -> str:
    """Compile a statement for PostgreSQL, raising if it cannot compile."""
    dialect_factory = cast("Any", postgresql.dialect)
    return str(cast("Any", statement).compile(dialect=dialect_factory()))


class _FakeResult:
    """Result double exposing the shapes ProjectService consumes."""

    def __init__(self, rows: Any) -> None:  # noqa: ANN401
        self._rows = rows

    def first(self) -> Any:  # noqa: ANN401
        """Return the first row, or None when the result is empty."""
        return self._rows[0] if self._rows else None

    def one(self) -> Any:  # noqa: ANN401
        """Return the single row of a scalar result."""
        return self._rows[0]

    def all(self) -> Any:  # noqa: ANN401
        """Return every row as a list."""
        return list(self._rows)


class _FakeSession:
    """AsyncSession double answering ProjectService statements from canned data.

    SELECT statements are routed by the tables they touch: the project row
    comes from the configured project, count(*) statements over ``executions``
    alone report non-terminal runs owned by the project, and count(*)
    statements that reach ``invocations`` or ``file_metadata`` report the
    non-terminal runs builtin workflows recorded on the project's behalf.
    Everything else selects nothing. DELETE statements are recorded so the
    cascade ordering can be asserted.
    """

    def __init__(self, *, project: Project, active_linked_runs: int, active_project_runs: int = 0) -> None:
        self._project = project
        self._active_linked_runs = active_linked_runs
        self._active_project_runs = active_project_runs
        self.statements: list[str] = []

    async def exec(self, statement: Any) -> _FakeResult:  # noqa: ANN401
        """Record the statement and answer it from the canned data."""
        sql = _render(statement)
        self.statements.append(sql)

        if sql.startswith("DELETE "):
            return _FakeResult([])
        if "count(*)" in sql:
            if "FROM invocations" in sql or "FROM file_metadata" in sql:
                return _FakeResult([self._active_linked_runs])
            if "FROM executions" in sql:
                return _FakeResult([self._active_project_runs])
            return _FakeResult([0])
        if "FROM projects" in sql and "FROM executions" not in sql:
            return _FakeResult([self._project])
        return _FakeResult([])

    async def scalar(self, statement: Any) -> Any:  # noqa: ANN401
        """Answer scalar queries through the same routing as exec()."""
        result = await self.exec(statement)
        return result.first()

    async def delete(self, instance: Any) -> None:  # noqa: ANN401
        """Record an ORM delete request."""

    async def add(self, instance: Any) -> None:  # noqa: ANN401
        """Record an ORM add request."""

    async def commit(self) -> None:
        """Record a commit."""


def _user() -> User:
    """Return a plain user instance the service can carry for auditing."""
    return User(username="testuser", email="test@example.com", first_name="Test")


def _deleteable_project() -> Project:
    """Return a project the delete guards do not protect."""
    return Project(id=uuid4(), name="doomed", description=None, is_builtin=False, is_default=False)


async def test_delete_project_refused_while_linked_builtin_run_active(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deleting a project running a builtin agent invocation is refused.

    No execution row belongs to the project itself: the builtin agent run is
    stored under the built-in project and linked from the invocation, so the
    delete must raise the active-executions conflict.
    """
    # If the guard is missing, the delete runs into external cleanup; keep it
    # from touching the execution plane so the failure stays about the guard.
    monkeypatch.setattr("syntara.projects.service.delete_execution_plane_work_items", AsyncMock())
    project = _deleteable_project()
    session = _FakeSession(project=project, active_project_runs=0, active_linked_runs=1)
    service = ProjectService(session=cast("AsyncSession", session), user=_user())

    with pytest.raises(ProjectHasActiveExecutionsError) as exc_info:
        await service.delete_project(project.id)

    assert exc_info.value.active_count == 1


async def test_delete_project_cascade_deletes_linked_builtin_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once all linked runs finished, the cascade deletes their execution rows.

    The linked rows must go before the invocation and file rows they are
    linked from, or completed builtin runs survive the project delete.
    """
    monkeypatch.setattr("syntara.projects.service.delete_execution_plane_work_items", AsyncMock())
    project = _deleteable_project()
    session = _FakeSession(project=project, active_project_runs=0, active_linked_runs=0)
    service = ProjectService(session=cast("AsyncSession", session), user=_user())

    await service.delete_project(project.id)

    statements = session.statements
    linked_deletes = [
        sql
        for sql in statements
        if sql.startswith("DELETE FROM executions") and "FROM invocations" in sql and "FROM file_metadata" in sql
    ]
    assert len(linked_deletes) == 1, "cascade must delete executions linked from the project's invocations/files"

    linked_delete_at = statements.index(linked_deletes[0])
    invocations_delete_at = next(i for i, sql in enumerate(statements) if sql.startswith("DELETE FROM invocations"))
    files_delete_at = next(i for i, sql in enumerate(statements) if sql.startswith("DELETE FROM file_metadata"))
    assert linked_delete_at < invocations_delete_at, "linked runs must be deleted while their invocations exist"
    assert linked_delete_at < files_delete_at, "linked runs must be deleted while their files exist"
