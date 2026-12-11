"""Regression tests for a delete that lost its row to a concurrent request.

A losing ``UsersService.delete_user`` must surface as a not-found error and
must not commit any partial cleanup.
"""

from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.auth.exceptions import UserNotFoundError
from syntara.core.models import User
from syntara.users.services.user_service import UsersService


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="admin", email="admin@example.com", first_name="Admin", is_enabled=True)


def _make_session(rowcount: int) -> AsyncMock:
    """Build a mock session whose exec results always report ``rowcount``."""
    session = AsyncMock(spec=AsyncSession)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    exec_result = Mock()
    exec_result.rowcount = rowcount
    session.exec = AsyncMock(return_value=exec_result)
    return session


@pytest.mark.asyncio
async def test_delete_user_lost_row_raises_not_found() -> None:
    """A delete matching no row (rowcount 0) fails as not-found without committing."""
    target_user = _make_user()
    session = _make_session(rowcount=0)
    service = UsersService(session=session, user=_make_user())

    with (
        patch.object(service, "get_user_by_id", new_callable=AsyncMock, return_value=target_user),
        patch.object(service, "_ensure_other_admins_exist", new_callable=AsyncMock),
    ):
        with pytest.raises(UserNotFoundError):
            await service.delete_user(target_user.id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_user_winning_delete_commits_once() -> None:
    """A delete that matches its row commits exactly once."""
    target_user = _make_user()
    session = _make_session(rowcount=1)
    service = UsersService(session=session, user=_make_user())

    with (
        patch.object(service, "get_user_by_id", new_callable=AsyncMock, return_value=target_user),
        patch.object(service, "_ensure_other_admins_exist", new_callable=AsyncMock),
    ):
        await service.delete_user(target_user.id)

    session.commit.assert_awaited_once()
