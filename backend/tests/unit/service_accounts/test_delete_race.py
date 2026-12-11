"""Regression tests for service-account deletes that lost their row to a concurrent request.

Losing ``ServiceAccountService.delete_service_account`` must surface as a
not-found error, and losing ``ServiceAccountCredentialService.delete_credential``
as a credential-not-found error; neither may commit.
"""

from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from syntara.core.models import User
from syntara.service_accounts.exceptions import (
    ServiceAccountCredentialNotFoundError,
    ServiceAccountNotFoundError,
)
from syntara.service_accounts.services.credential_service import ServiceAccountCredentialService
from syntara.service_accounts.services.service_account_service import ServiceAccountService


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="admin", email="admin@example.com", first_name="Admin", is_enabled=True)


def _make_session(rowcount: int) -> AsyncMock:
    """Build a mock session whose exec results always report ``rowcount``."""
    session = AsyncMock(spec=AsyncSession)
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    exec_result = Mock()
    exec_result.rowcount = rowcount
    session.exec = AsyncMock(return_value=exec_result)
    return session


@pytest.mark.asyncio
async def test_delete_service_account_lost_row_raises_not_found() -> None:
    """A delete matching no row (rowcount 0) fails as not-found without committing."""
    service_account = Mock()
    service_account.id = uuid4()
    service_account.name = "raced-sa"
    session = _make_session(rowcount=0)
    service = ServiceAccountService(session, _make_user())

    with patch.object(service, "get_service_account", new_callable=AsyncMock, return_value=service_account):
        with pytest.raises(ServiceAccountNotFoundError, match="not found"):
            await service.delete_service_account(service_account.id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_service_account_winning_delete_commits_once() -> None:
    """A delete that matches its row commits exactly once."""
    service_account = Mock()
    service_account.id = uuid4()
    service_account.name = "kept-sa"
    session = _make_session(rowcount=1)
    service = ServiceAccountService(session, _make_user())

    with patch.object(service, "get_service_account", new_callable=AsyncMock, return_value=service_account):
        await service.delete_service_account(service_account.id)

    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_sa_credential_lost_row_raises_not_found() -> None:
    """A credential delete matching no row (rowcount 0) fails as not-found without committing."""
    credential = Mock()
    credential.id = uuid4()
    session = _make_session(rowcount=0)
    service = ServiceAccountCredentialService(session, _make_user())

    with patch.object(service, "get_credential", new_callable=AsyncMock, return_value=credential):
        with pytest.raises(ServiceAccountCredentialNotFoundError, match="not found"):
            await service.delete_credential(credential.id, service_account_id=uuid4())

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_sa_credential_winning_delete_commits_once() -> None:
    """A credential delete that matches its row commits exactly once."""
    credential = Mock()
    credential.id = uuid4()
    session = _make_session(rowcount=1)
    service = ServiceAccountCredentialService(session, _make_user())

    with patch.object(service, "get_credential", new_callable=AsyncMock, return_value=credential):
        await service.delete_credential(credential.id, service_account_id=uuid4())

    session.commit.assert_awaited_once()
