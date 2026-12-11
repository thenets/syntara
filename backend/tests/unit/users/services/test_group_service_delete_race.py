"""Regression tests for group deletes that lost their row to a concurrent request.

Losing ``GroupsService.delete_group`` must surface as a not-found error and
losing ``GroupsService.remove_member`` as a not-a-member error; neither may
commit or dispatch a membership event.
"""

from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.auth.exceptions import GroupNotFoundError, UserNotInGroupError
from syntara.core.models import User
from syntara.core.models.group import Group
from syntara.users.services.group_service import GroupsService


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="alice", email="alice@example.com", first_name="Alice", is_enabled=True)


def _make_group() -> Group:
    return Group(id=uuid4(), name="developers", description="Devs", is_builtin=False, labels={})


def _make_session(rowcount: int, *, membership_found: bool) -> AsyncMock:
    """Build a mock session reporting ``rowcount`` and optional membership rows."""
    session = AsyncMock(spec=AsyncSession)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    exec_result = Mock()
    exec_result.rowcount = rowcount
    exec_result.one_or_none.return_value = uuid4() if membership_found else None
    session.exec = AsyncMock(return_value=exec_result)
    return session


@pytest.mark.asyncio
async def test_delete_group_lost_row_raises_not_found() -> None:
    """A delete matching no row (rowcount 0) fails as not-found without committing."""
    group = _make_group()
    session = _make_session(rowcount=0, membership_found=False)
    service = GroupsService(session=session, user=_make_user())

    with patch.object(service, "get_group_by_id", new_callable=AsyncMock, return_value=group):
        with pytest.raises(GroupNotFoundError):
            await service.delete_group(group.id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_group_winning_delete_commits_once() -> None:
    """A delete that matches its row commits exactly once."""
    group = _make_group()
    session = _make_session(rowcount=1, membership_found=False)
    service = GroupsService(session=session, user=_make_user())

    with patch.object(service, "get_group_by_id", new_callable=AsyncMock, return_value=group):
        await service.delete_group(group.id)

    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_remove_member_lost_row_raises_not_in_group() -> None:
    """Removing a membership row another request already removed fails with no side effects."""
    group = _make_group()
    member = _make_user()
    session = _make_session(rowcount=0, membership_found=True)
    service = GroupsService(session=session, user=_make_user())

    with (
        patch.object(service, "get_group_by_id", new_callable=AsyncMock, return_value=group),
        patch(
            "syntara.users.services.group_service.get_user_by_id",
            new_callable=AsyncMock,
            return_value=member,
        ),
        patch.object(service, "_guard_last_admin_removal", new_callable=AsyncMock),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        with pytest.raises(UserNotInGroupError):
            await service.remove_member(group.id, member.id)

    session.commit.assert_not_awaited()
    mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_remove_member_winning_delete_emits_single_event() -> None:
    """Removing an existing membership commits once and dispatches exactly one event."""
    group = _make_group()
    member = _make_user()
    session = _make_session(rowcount=1, membership_found=True)
    service = GroupsService(session=session, user=_make_user())

    with (
        patch.object(service, "get_group_by_id", new_callable=AsyncMock, return_value=group),
        patch(
            "syntara.users.services.group_service.get_user_by_id",
            new_callable=AsyncMock,
            return_value=member,
        ),
        patch.object(service, "_guard_last_admin_removal", new_callable=AsyncMock),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        await service.remove_member(group.id, member.id)

    session.commit.assert_awaited_once()
    mock_dispatch.assert_called_once()
    event = mock_dispatch.call_args.args[0]
    assert event.action == "removed"
    assert event.group_id == group.id
