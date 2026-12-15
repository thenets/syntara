"""Unit tests for deleting pending approval requests.

A pending approval backs a workflow's approval activity: the Temporal activity
stays open until the decision signal completes it. Deleting the row while the
execution is still live would strand that activity until its decision window
expires, so the delete must be refused. Rows whose execution has finished (or
that no longer reference an execution at all) are stray and stay deletable.

These tests are plain unit tests: the session is mocked, no database is used.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from syntara.approvals.models import ApprovalRequest, ApprovalRequestStatus
from syntara.approvals.services.approval_service import ApprovalService
from syntara.auth.passwords import hash_password
from syntara.core.models import User
from syntara.workflows.models.execution import ExecutionStatus

_LIVE_EXECUTION_STATUSES = [ExecutionStatus.PAUSED, ExecutionStatus.RUNNING]

_FINISHED_EXECUTION_STATUSES = [
    ExecutionStatus.COMPLETED,
    ExecutionStatus.COMPLETED_WITH_ERRORS,
    ExecutionStatus.FAILED,
    ExecutionStatus.CANCELLED,
]


def _make_user() -> User:
    """Build a transient user for service construction."""
    suffix = uuid4().hex[:8]
    return User(
        username=f"deleter-{suffix}",
        email=f"deleter-{suffix}@example.com",
        first_name="Deleter",
        last_name="User",
        password_hash=hash_password("password123"),
        is_enabled=True,
    )


def _make_pending_approval() -> ApprovalRequest:
    """Build a transient pending approval for a live execution."""
    return ApprovalRequest(
        id=uuid4(),
        execution_id=uuid4(),
        approval_node_id="approval_1",
        project_id=uuid4(),
        name="Test Approval",
        timeout_at=None,
        status=ApprovalRequestStatus.PENDING,
        workflow_context={"workflow_id": str(uuid4()), "workflow_name": "Test Workflow", "inputs": {}},
        next_step_approved={"id": "approved_step", "name": "Approved Step", "type": "task"},
        next_step_rejected=None,
    )


def _make_session(execution: object | None) -> AsyncMock:
    """Build a mocked session whose ``get`` returns the given execution row."""
    session = AsyncMock()
    session.get = AsyncMock(return_value=execution)
    delete_result = Mock()
    delete_result.rowcount = 1
    session.exec = AsyncMock(return_value=delete_result)
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


async def _delete(approval: ApprovalRequest, session: AsyncMock) -> None:
    """Run ApprovalService.delete with authorization and lookups mocked."""
    service = ApprovalService(session, _make_user())
    with (
        patch.object(ApprovalService, "_get_approval_by_id", new_callable=AsyncMock) as mock_get,
        patch.object(ApprovalService, "_is_user_authorized_approver", new_callable=AsyncMock) as mock_authz,
    ):
        mock_get.return_value = approval
        mock_authz.return_value = True
        await service.delete(approval.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_status", _LIVE_EXECUTION_STATUSES)
async def test_delete_refused_while_execution_is_live(execution_status: ExecutionStatus) -> None:
    """A pending approval a live execution waits on must not be deletable."""
    approval = _make_pending_approval()
    execution = SimpleNamespace(status=execution_status)
    session = _make_session(execution)

    refused_error: BaseException | None = None
    try:
        await _delete(approval, session)
    except Exception as exc:
        refused_error = exc

    # The execution must be looked up and the delete rolled back, never committed.
    session.get.assert_awaited_once()
    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()

    from syntara.approvals.exceptions import ApprovalAwaitedByExecutionError

    assert isinstance(refused_error, ApprovalAwaitedByExecutionError)
    assert refused_error.approval_id == approval.id
    assert refused_error.execution_id == approval.execution_id


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_status", _FINISHED_EXECUTION_STATUSES)
async def test_delete_removes_stray_row_after_execution_finished(execution_status: ExecutionStatus) -> None:
    """A pending approval whose execution reached a terminal state is a stray row."""
    approval = _make_pending_approval()
    execution = SimpleNamespace(status=execution_status)
    session = _make_session(execution)

    await _delete(approval, session)

    session.exec.assert_awaited_once()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_removes_stray_row_when_execution_is_missing() -> None:
    """A pending approval referencing no execution row is a stray row."""
    approval = _make_pending_approval()
    session = _make_session(None)

    await _delete(approval, session)

    session.exec.assert_awaited_once()
    session.commit.assert_awaited_once()
