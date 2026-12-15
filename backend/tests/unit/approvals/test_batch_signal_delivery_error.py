"""Batch decisions must report workflow signal delivery failures.

A batch decision is committed before workflow signals are sent, so a failed
signal cannot fail the request. The per-decision result must therefore carry
the delivery error instead of reporting an unqualified success — the single
``decide`` path already reports ``signal_delivery_error`` the same way.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from syntara.approvals.models import (
    ApprovalRequest,
    ApprovalRequestStatus,
    BatchApprovalDecision,
    BatchApprovalResult,
)
from syntara.approvals.services.approval_service import ApprovalService
from syntara.core.models import User


def _make_user() -> User:
    """Build an in-memory user; no database row is needed for signal sending."""
    suffix = uuid4().hex[:8]
    return User(
        username=f"actor-{suffix}",
        email=f"actor-{suffix}@example.com",
        is_enabled=True,
    )


def _make_approval() -> ApprovalRequest:
    """Build an in-memory pending approval request."""
    return ApprovalRequest(
        execution_id=uuid4(),
        approval_node_id="node_1",
        project_id=uuid4(),
        name="Signal delivery approval",
        timeout_at=None,
        status=ApprovalRequestStatus.PENDING,
        workflow_context={"workflow_id": str(uuid4()), "workflow_name": "Test Workflow", "inputs": {}},
        next_step_approved={"id": "test_step", "name": "Test Step", "type": "task"},
        next_step_rejected=None,
    )


def _make_service() -> ApprovalService:
    """Build an ApprovalService around a mocked session (no database)."""
    return ApprovalService(AsyncMock(), _make_user())


def _patched_workflow_client(mock_cls: AsyncMock, *, side_effect: BaseException | None) -> AsyncMock:
    """Configure the patched WorkflowApiClient class to yield a mock client."""
    client = AsyncMock()
    client.send_approval_signal = AsyncMock(side_effect=side_effect)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    mock_cls.return_value = client
    return client


@pytest.mark.asyncio
async def test_batch_result_reports_signal_delivery_error() -> None:
    """A failed workflow signal is recorded on the successful decision's result."""
    service = _make_service()
    approval = _make_approval()
    decision = BatchApprovalDecision(approval_id=approval.id, status="approved", note="ok")
    result = BatchApprovalResult(approval_id=approval.id, success=True, status=ApprovalRequestStatus.APPROVED)

    with patch("syntara.approvals.services.approval_service.WorkflowApiClient") as mock_cls:
        _patched_workflow_client(mock_cls, side_effect=RuntimeError("workflow engine unreachable"))
        await service._send_workflow_signals([result], [decision], {approval.id: approval})

    assert result.success is True, "the decision itself still succeeded"
    assert result.signal_delivery_error == "Workflow signal delivery failed"


@pytest.mark.asyncio
async def test_batch_result_without_signal_error_stays_clean() -> None:
    """A delivered signal leaves the result's delivery error unset."""
    service = _make_service()
    approval = _make_approval()
    decision = BatchApprovalDecision(approval_id=approval.id, status="approved", note="ok")
    result = BatchApprovalResult(approval_id=approval.id, success=True, status=ApprovalRequestStatus.APPROVED)

    with patch("syntara.approvals.services.approval_service.WorkflowApiClient") as mock_cls:
        client = _patched_workflow_client(mock_cls, side_effect=None)
        await service._send_workflow_signals([result], [decision], {approval.id: approval})

    client.send_approval_signal.assert_awaited_once()
    assert result.signal_delivery_error is None
