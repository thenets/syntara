"""Regression tests for a delete that lost its row to a concurrent request.

A losing ``RoleService.delete_role`` must surface as a not-found error and
must not commit or dispatch a second role-deleted lifecycle event.
"""

from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.authz.exceptions import RoleNotFoundError
from syntara.authz.models.role import Role
from syntara.authz.services.role_service import RoleService
from syntara.core.models import User


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="admin", email="admin@example.com", first_name="Admin", is_enabled=True)


def _make_role(role_id: UUID) -> Role:
    return Role(
        id=role_id,
        name="raced-role",
        description="Some role",
        is_builtin=False,
        scope="system",
        policy_names=[],
        labels={},
    )


def _make_session(rowcount: int) -> AsyncMock:
    """Build a mock session whose exec results always report ``rowcount``."""
    session = AsyncMock(spec=AsyncSession)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    exec_result = Mock()
    exec_result.rowcount = rowcount
    exec_result.all.return_value = []
    session.exec = AsyncMock(return_value=exec_result)
    return session


@pytest.mark.asyncio
async def test_delete_role_lost_row_raises_not_found() -> None:
    """A delete matching no row (rowcount 0) fails as not-found with no side effects."""
    role_id = uuid4()
    role = _make_role(role_id)
    session = _make_session(rowcount=0)
    service = RoleService(session=session, user=_make_user())

    with (
        patch.object(service, "get_role_read", return_value=None),
        patch.object(service, "get_role", new_callable=AsyncMock, return_value=role),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        with pytest.raises(RoleNotFoundError, match="not found"):
            await service.delete_role(role_id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()
    mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_delete_role_winning_delete_emits_single_event() -> None:
    """A delete that matches its row commits once and dispatches exactly one event."""
    role_id = uuid4()
    role = _make_role(role_id)
    session = _make_session(rowcount=1)
    service = RoleService(session=session, user=_make_user())

    with (
        patch.object(service, "get_role_read", return_value=None),
        patch.object(service, "get_role", new_callable=AsyncMock, return_value=role),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        await service.delete_role(role_id)

    session.commit.assert_awaited_once()
    mock_dispatch.assert_called_once()
    event = mock_dispatch.call_args.args[0]
    assert event.action == "deleted"
    assert event.role_id == role_id
    assert event.role_name == "raced-role"
