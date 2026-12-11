"""Regression tests for a revoke that lost its row to a concurrent request.

A losing ``RoleAssignmentService.revoke`` must surface as the same
validation error as a sequential revoke of a missing assignment and must
not commit or dispatch a second role-revoked event.
"""

from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.authz.models.assignments import RoleAssignment
from syntara.authz.services.role_assignment_service import RoleAssignmentService
from syntara.core.exceptions import SafeValueError
from syntara.core.models import User


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="admin", email="admin@example.com", first_name="Admin", is_enabled=True)


def _make_assignment(assignment_id: UUID) -> RoleAssignment:
    return RoleAssignment(
        id=assignment_id,
        principal_id=uuid4(),
        role_name="editor",
        project_id=None,
        is_builtin=False,
    )


def _make_session(rowcount: int, assignment: RoleAssignment) -> AsyncMock:
    """Build a mock session that finds the assignment and reports ``rowcount`` on deletes."""
    session = AsyncMock(spec=AsyncSession)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    exec_result = Mock()
    exec_result.rowcount = rowcount
    exec_result.first.return_value = assignment
    session.exec = AsyncMock(return_value=exec_result)
    return session


@pytest.mark.asyncio
async def test_revoke_lost_row_raises_not_found() -> None:
    """A revoke matching no row (rowcount 0) fails with no side effects."""
    assignment_id = uuid4()
    assignment = _make_assignment(assignment_id)
    session = _make_session(rowcount=0, assignment=assignment)
    service = RoleAssignmentService(session=session, current_user=_make_user())

    with (
        patch.object(
            service,
            "_resolve_assignment_identity",
            new_callable=AsyncMock,
            return_value=("alice", "user", None),
        ),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        with pytest.raises(SafeValueError, match="not found"):
            await service.revoke(assignment_id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()
    mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_revoke_winning_delete_emits_single_event() -> None:
    """A revoke that matches its row commits once and dispatches exactly one event."""
    assignment_id = uuid4()
    assignment = _make_assignment(assignment_id)
    session = _make_session(rowcount=1, assignment=assignment)
    service = RoleAssignmentService(session=session, current_user=_make_user())

    with (
        patch.object(
            service,
            "_resolve_assignment_identity",
            new_callable=AsyncMock,
            return_value=("alice", "user", None),
        ),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        await service.revoke(assignment_id)

    session.commit.assert_awaited_once()
    mock_dispatch.assert_called_once()
    event = mock_dispatch.call_args.args[0]
    assert event.action == "revoked"
    assert event.assignment_id == assignment_id
