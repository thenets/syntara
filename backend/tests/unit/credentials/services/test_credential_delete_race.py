"""Regression tests for a credential delete that lost its row to a concurrent request.

A losing ``CredentialService.delete_credential`` must surface as a
not-found error and must not commit or dispatch a second credential-deleted
lifecycle event.
"""

from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest

from syntara.core.models import User
from syntara.credentials.exceptions import CredentialNotFoundError
from syntara.credentials.models.credential import Credential
from syntara.credentials.services.credential_service import CredentialService


def _make_user() -> User:
    """Build a lightweight in-memory user for service construction."""
    return User(id=uuid4(), username="admin", email="admin@example.com", first_name="Admin", is_enabled=True)


def _make_credential() -> Credential:
    return Credential(
        id=uuid4(),
        name="raced-credential",
        credential_type_id=uuid4(),
        secret_id=None,
        enabled=True,
        project_id=uuid4(),
        created_by=uuid4(),
    )


def _make_session(rowcount: int) -> MagicMock:
    """Build a mock session whose exec results always report ``rowcount``."""
    session = MagicMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.flush = AsyncMock()
    session.delete = AsyncMock()
    session.get = AsyncMock(return_value=None)
    exec_result = Mock()
    exec_result.rowcount = rowcount
    session.exec = AsyncMock(return_value=exec_result)
    return session


def _make_service(session: MagicMock) -> CredentialService:
    return CredentialService(session, _make_user(), MagicMock())


@pytest.mark.asyncio
async def test_delete_credential_lost_row_raises_not_found() -> None:
    """A delete matching no row (rowcount 0) fails as not-found with no side effects."""
    credential = _make_credential()
    session = _make_session(rowcount=0)
    service = _make_service(session)

    with (
        patch.object(service, "_get_or_raise", new_callable=AsyncMock, return_value=credential),
        patch.object(service, "get_integration_counts", new_callable=AsyncMock, return_value={}),
        patch.object(service, "get_workflow_counts", new_callable=AsyncMock, return_value={}),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        with pytest.raises(CredentialNotFoundError, match="not found"):
            await service.delete_credential(credential.id)

    session.commit.assert_not_awaited()
    session.delete.assert_not_awaited()
    mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_delete_credential_winning_delete_emits_single_event() -> None:
    """A delete that matches its row commits once and dispatches exactly one event."""
    credential = _make_credential()
    session = _make_session(rowcount=1)
    service = _make_service(session)

    with (
        patch.object(service, "_get_or_raise", new_callable=AsyncMock, return_value=credential),
        patch.object(service, "get_integration_counts", new_callable=AsyncMock, return_value={}),
        patch.object(service, "get_workflow_counts", new_callable=AsyncMock, return_value={}),
        patch("syntara.audit.dispatcher.AuditEventDispatcher.dispatch") as mock_dispatch,
    ):
        await service.delete_credential(credential.id)

    session.commit.assert_awaited_once()
    mock_dispatch.assert_called_once()
    event = mock_dispatch.call_args.args[0]
    assert event.action == "deleted"
    assert event.credential_id == credential.id
