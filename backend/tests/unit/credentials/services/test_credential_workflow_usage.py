"""Unit tests for the query shape of credential workflow usage lookups.

The usage lookups in CredentialService must evaluate the credential JSON-path
match only against the latest version of each workflow. The latest version is
fetched per workflow through a lateral join driven from the workflow table, so
PostgreSQL runs one indexed version lookup per workflow instead of scanning
and JSON-path-filtering every saved version row.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from syntara.credentials.services.credential_service import CredentialService


def _make_service() -> tuple[MagicMock, CredentialService]:
    """Build a CredentialService over a mocked session; return (mock_session, service)."""
    session = MagicMock()
    session.exec = AsyncMock()
    user = MagicMock()
    user.id = uuid4()
    secret_service = MagicMock()
    return session, CredentialService(session, user, secret_service)


def _executed_sql(mock_session: MagicMock) -> str:
    """Return the (whitespace-normalized) SQL of the single executed statement."""
    assert mock_session.exec.await_count == 1
    stmt: Any = mock_session.exec.call_args[0][0]
    return " ".join(str(stmt.compile(dialect=postgresql.dialect())).split())  # type: ignore[no-untyped-call]


class TestWorkflowUsageLatestVersionScope:
    """Both usage lookups stay scoped to the latest version of each workflow."""

    @pytest.mark.asyncio
    async def test_get_workflow_counts_matches_only_latest_version_per_workflow(self) -> None:
        mock_session, service = _make_service()
        cid_used, cid_unused = uuid4(), uuid4()
        project_id = uuid4()
        mock_result = MagicMock()
        mock_result.one_or_none.return_value = (3, 0)
        mock_session.exec.return_value = mock_result

        counts = await service.get_workflow_counts([cid_used, cid_unused], project_id=project_id)

        assert counts == {cid_used: 3, cid_unused: 0}
        sql = _executed_sql(mock_session)
        # Version rows are fetched one-per-workflow through the lateral join
        # (backwards scan of the (workflow_id, version) index), not by joining
        # and grouping the whole workflow_versions table.
        assert "JOIN LATERAL" in sql
        assert "FROM workflow_versions WHERE workflow_versions.workflow_id = workflows.id" in sql
        assert "ORDER BY workflow_versions.version DESC" in sql
        assert "LIMIT" in sql
        # The expensive JSON-path predicate runs on the lateral row, never on
        # an unrestricted scan of workflow_versions.
        assert "jsonb_path_exists(latest_version.workflow_definition" in sql
        assert "jsonb_path_exists(workflow_versions.workflow_definition" not in sql
        # Project scoping applies to the driving workflow table before any
        # version row is read.
        assert "workflows.project_id =" in sql

    @pytest.mark.asyncio
    async def test_query_workflows_by_credential_ids_matches_only_latest_version(self) -> None:
        mock_session, service = _make_service()
        credential_id = uuid4()
        project_id = uuid4()
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_session.exec.return_value = mock_result

        rows = await service._query_workflows_by_credential_ids([credential_id], project_id=project_id)

        assert rows == []
        sql = _executed_sql(mock_session)
        assert "JOIN LATERAL" in sql
        assert "FROM workflow_versions WHERE workflow_versions.workflow_id = workflows.id" in sql
        assert "ORDER BY workflow_versions.version DESC" in sql
        assert "LIMIT" in sql
        assert "jsonb_path_exists(latest_version.workflow_definition" in sql
        assert "jsonb_path_exists(workflow_versions.workflow_definition" not in sql
        assert "workflows.project_id =" in sql
