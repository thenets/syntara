"""Unit tests for the race between project deletion and execution starts.

A workflow can be created and started while a project delete is busy with its
slow external cleanup (Temporal schedules, file storage). The tests replay
that interleaving against an in-memory session double: no database, container
or network is involved, and rows appended while the delete runs play the part
of another client committing concurrently.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import BindParameter, Delete, Select, Update

from syntara.authz.exceptions import ProjectHasActiveExecutionsError
from syntara.core.models import User
from syntara.projects.service import ProjectService
from syntara.workflows.models.execution import TERMINAL_EXECUTION_STATUSES, Execution, ExecutionStatus
from syntara.workflows.models.workflow import Workflow

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sqlalchemy.sql.elements import ColumnElement


class _Rows:
    """Minimal stand-in for a SQLAlchemy result set."""

    def __init__(self, rows: Sequence[object]) -> None:
        self._rows = list(rows)

    def all(self) -> list[object]:
        return list(self._rows)

    def first(self) -> object:
        return self._rows[0] if self._rows else None


def _bind_values(criterion: ColumnElement[bool]) -> list[object]:
    """Extract the bound values of an IN or equality predicate."""
    right: Any = criterion.right
    while not isinstance(right, BindParameter) and hasattr(right, "element"):
        right = right.element
    if not isinstance(right, BindParameter):
        pytest.fail(f"unsupported predicate shape: {criterion!r}")
    value = right.value
    if value is None:
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    return [value]


def _is_execution_delete(statement: Delete) -> bool:
    """Return whether a delete statement predicates on execution columns."""
    criterion = statement.whereclause
    left = getattr(criterion, "left", None)
    return getattr(left, "table", None) is _EXECUTION_TABLE


# SQLModel classes expose their mapped table at runtime; the class typing
# does not carry it, so go through a dynamically typed alias.
_execution_model: Any = Execution
_EXECUTION_TABLE = _execution_model.__table__


class _FakeSession:
    """In-memory session double replaying the delete-versus-start race.

    ``workflows`` and ``executions`` model the committed rows a real database
    would show to a fresh statement. Rows appended while the delete runs
    simulate another client creating and starting a workflow concurrently.
    Workflow lock selects return the rows currently visible, so a second lock
    statement sees rows committed after the first one, exactly like READ
    COMMITTED. Execution deletes are applied in memory according to their
    predicate, so which rows they sweep can be asserted directly.
    """

    def __init__(self) -> None:
        self.workflows: list[Workflow] = []
        self.executions: list[Execution] = []
        self.statements: list[Select[Any] | Delete | Update] = []
        self.on_execution_delete: Callable[[], None] | None = None

    async def exec(self, statement: Select[Any] | Delete | Update) -> _Rows:
        self.statements.append(statement)
        if isinstance(statement, Select) and self._selects_workflow(statement):
            return _Rows(list(self.workflows))
        if isinstance(statement, Delete) and _is_execution_delete(statement):
            if self.on_execution_delete is not None:
                self.on_execution_delete()
            self._apply_execution_delete(statement)
        return _Rows([])

    async def scalar(self, statement: Select[Any]) -> int:
        """Count non-terminal executions among the currently visible workflows."""
        visible_wf_ids = {w.id for w in self.workflows}
        return sum(
            1
            for ex in self.executions
            if ex.workflow_id in visible_wf_ids and ex.status not in TERMINAL_EXECUTION_STATUSES
        )

    @staticmethod
    def _selects_workflow(statement: Select[Any]) -> bool:
        """Return whether the statement is a select of Workflow rows."""
        return bool(statement.column_descriptions) and statement.column_descriptions[0]["entity"] is Workflow

    def _apply_execution_delete(self, statement: Delete) -> None:
        """Apply the scoped delete in memory, the way the database would."""
        criterion: Any = statement.whereclause
        assert criterion is not None, "the execution delete must be scoped"
        if criterion.left.key == "workflow_id":
            wf_ids = set(_bind_values(criterion))
            self.executions = [ex for ex in self.executions if ex.workflow_id not in wf_ids]
        else:
            project_ids = set(_bind_values(criterion))
            self.executions = [ex for ex in self.executions if ex.project_id not in project_ids]


def _workflow(project_id: UUID) -> Workflow:
    """Build a workflow row belonging to the project being deleted."""
    return Workflow(id=uuid4(), name=f"wf-{uuid4().hex[:8]}", project_id=project_id, current_version=1)


def _execution(project_id: UUID, workflow_id: UUID, status: ExecutionStatus) -> Execution:
    """Build an execution row for a workflow of the project being deleted."""
    return Execution(
        id=uuid4(),
        workflow_id=workflow_id,
        workflow_version_id=uuid4(),
        project_id=project_id,
        temporal_workflow_id=f"temporal-{uuid4().hex}",
        status=status,
    )


def _make_service(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> ProjectService:
    """Build a ProjectService on the fake session, stubbing external cleanup."""
    service = ProjectService(session, User(id=uuid4()))  # type: ignore[arg-type]

    async def _noop_cleanup(project_id: UUID) -> None:
        del project_id

    monkeypatch.setattr(service, "_cleanup_temporal_schedules", _noop_cleanup)
    monkeypatch.setattr(service, "_cleanup_file_storage", _noop_cleanup)
    monkeypatch.setattr("syntara.projects.service.delete_execution_plane_work_items", AsyncMock())
    return service


async def test_delete_aborts_when_execution_starts_during_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workflow created with a running execution during cleanup aborts the delete.

    The delete holds a FOR UPDATE lock on the workflows it saw when it started,
    but the slow external cleanup afterwards lets another client add a workflow
    and start an execution in parallel. The delete must notice it before
    touching the database and refuse with a conflict, instead of sweeping the
    execution row of a Temporal workflow that keeps running untracked.
    """
    project_id = uuid4()
    session = _FakeSession()
    existing_wf = _workflow(project_id)
    session.workflows.append(existing_wf)

    async def _cleanup_creates_running_workflow(project_id: UUID) -> None:
        # Another client creates and starts a workflow while the delete is
        # busy removing files from object storage.
        racing_wf = _workflow(project_id)
        session.workflows.append(racing_wf)
        session.executions.append(_execution(project_id, racing_wf.id, ExecutionStatus.RUNNING))

    service = _make_service(monkeypatch, session)
    monkeypatch.setattr(service, "_cleanup_file_storage", _cleanup_creates_running_workflow)

    with pytest.raises(ProjectHasActiveExecutionsError) as excinfo:
        await service._cascade_cleanup_project_resources(project_id)

    assert excinfo.value.active_count == 1
    # Nothing was deleted: the refusal happens before the first DELETE runs.
    assert not [stmt for stmt in session.statements if isinstance(stmt, Delete)]


async def test_cascade_never_sweeps_execution_started_during_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """An execution started after the final workflow lock keeps its row.

    Executions are deleted through the workflow ids locked for the delete, so
    an execution that appears after the lock survives the cascade instead of
    being swept while its Temporal workflow keeps running.
    """
    project_id = uuid4()
    session = _FakeSession()
    locked_wf = _workflow(project_id)
    locked_exec = _execution(project_id, locked_wf.id, ExecutionStatus.COMPLETED)
    session.workflows.append(locked_wf)
    session.executions.append(locked_exec)

    async def _cleanup_creates_finished_workflow(project_id: UUID) -> None:
        # A workflow created during cleanup with only terminal executions is
        # in scope once the lock is re-acquired, so its rows are deleted.
        finished_wf = _workflow(project_id)
        session.workflows.append(finished_wf)
        session.executions.append(_execution(project_id, finished_wf.id, ExecutionStatus.COMPLETED))

    service = _make_service(monkeypatch, session)
    monkeypatch.setattr(service, "_cleanup_file_storage", _cleanup_creates_finished_workflow)

    late_wf = _workflow(project_id)
    late_exec = _execution(project_id, late_wf.id, ExecutionStatus.RUNNING)

    def _start_inside_delete_window() -> None:
        # Another client's start lands after the delete re-checked the
        # workflows, i.e. after every lock and check has already passed.
        session.workflows.append(late_wf)
        session.executions.append(late_exec)

    session.on_execution_delete = _start_inside_delete_window

    await service._cascade_cleanup_project_resources(project_id)

    # Terminal executions of the locked workflows are deleted...
    assert locked_exec not in session.executions
    # ...and the execution started inside the delete window survives with its row.
    assert late_exec in session.executions

    # The execution delete is scoped through the locked workflow ids, not the
    # project, which is what keeps rows committed after the lock out of it.
    exec_delete = next(stmt for stmt in session.statements if isinstance(stmt, Delete) and _is_execution_delete(stmt))
    assert exec_delete.whereclause is not None
    assert exec_delete.whereclause.left.key == "workflow_id"
