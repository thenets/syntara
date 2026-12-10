"""Unit tests for IntegrationService timestamp stamping on the database clock.

``last_validated_at`` / ``last_refreshed_at`` drive the health-check and
resource-discovery schedules, which compare them against the database
clock. These tests pin the write side to that same clock (no database, no
containers): a worker whose local clock runs ahead must not be able to
persist a future-dated stamp, and a future-dated stamp already in storage
must not be trusted as evidence of a recent refresh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from syntara.integrations.adapters.protocol import DiscoverResult, ValidateResult
from syntara.integrations.exceptions import IntegrationCredentialRequiredError
from syntara.integrations.models.integration import (
    Integration,
    IntegrationRefreshStatus,
    IntegrationStatus,
    IntegrationSystemUpdate,
    IntegrationType,
)
from syntara.integrations.services.integration_service import IntegrationService

DB_TIME = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)


class _Result:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def one_or_none(self) -> object:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)

    def __iter__(self) -> object:
        return iter(self._rows)


class _FakeSession:
    """Minimal session: serves the integration row, the database clock, and empty joins."""

    def __init__(self, integration: Integration) -> None:
        self._integration = integration
        self.statements: list[Any] = []

    async def scalar(self, statement: object) -> datetime:
        self.statements.append(statement)
        return DB_TIME

    async def execute(self, statement: object) -> _Result:
        self.statements.append(statement)
        return _Result([])

    async def exec(self, statement: object) -> _Result:
        self.statements.append(statement)
        if "FROM integrations" in str(statement):
            return _Result([self._integration])
        return _Result([])

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass

    async def flush(self) -> None:
        pass

    async def close(self) -> None:
        pass

    def add(self, obj: object) -> None:
        pass


def _integration(**overrides: object) -> Integration:
    values: dict[str, Any] = {
        "name": f"clock-test-{uuid4().hex[:8]}",
        "integration_type": IntegrationType.MCP_SERVER,
        "configuration": {"integration_type": "mcp_server", "base_url": "https://mcp.example.invalid"},
        "created_by": uuid4(),
    }
    values.update(overrides)
    return Integration(**values)


def _llm_integration() -> Integration:
    return _integration(
        integration_type=IntegrationType.LLM_PROVIDER,
        configuration={
            "integration_type": "llm_provider",
            "base_url": "https://llm.example.invalid",
            "provider_hint": "custom",
        },
    )


def _service(session: _FakeSession) -> IntegrationService:
    return IntegrationService(session, SimpleNamespace(id=uuid4()))  # type: ignore[arg-type]


class _SettingsStub:
    def __init__(self, values: dict[str, int]) -> None:
        self._values = values

    async def get(self, key: str) -> int:
        return self._values[key]


def _patch_adapter(adapter: MagicMock) -> object:
    return patch(
        "syntara.integrations.services.integration_service.create_health_check_adapter",
        return_value=adapter,
    )


def _patch_settings() -> object:
    return patch(
        "syntara.integrations.services.integration_service.get_runtime_settings",
        return_value=_SettingsStub({"integrations.connection_test_timeout_seconds": 30}),
    )


class TestValidationStamps:
    """last_validated_at always carries the database clock, never the worker clock."""

    @pytest.mark.asyncio
    async def test_system_update_stamps_database_clock(self) -> None:
        integration = _integration()
        session = _FakeSession(integration)
        service = _service(session)

        await service.update_validation_status(
            integration.id, IntegrationSystemUpdate(validation_status=IntegrationStatus.AVAILABLE)
        )

        assert integration.last_validated_at == DB_TIME

    @pytest.mark.asyncio
    async def test_validation_success_stamps_database_clock(self) -> None:
        integration = _integration()
        session = _FakeSession(integration)
        service = _service(session)
        adapter = MagicMock()
        adapter.validate = AsyncMock(return_value=ValidateResult(success=True, checked_at=DB_TIME))

        with _patch_adapter(adapter), _patch_settings():
            await service.validate_integration(integration.id)

        assert integration.last_validated_at == DB_TIME

    @pytest.mark.asyncio
    async def test_validation_failure_stamps_database_clock(self) -> None:
        """The failure path (missing required credential) stamps from the database clock."""
        integration = _llm_integration()
        session = _FakeSession(integration)
        service = _service(session)

        with pytest.raises(IntegrationCredentialRequiredError):
            await service.validate_integration(integration.id)

        assert integration.last_validated_at == DB_TIME
        assert integration.validation_status == IntegrationStatus.ERROR


class TestRefreshStamps:
    """last_refreshed_at always carries the database clock, never the worker clock."""

    @pytest.mark.asyncio
    async def test_refresh_failure_stamps_database_clock(self) -> None:
        """The failure path (missing required credential) stamps from the database clock."""
        integration = _llm_integration()
        session = _FakeSession(integration)
        service = _service(session)

        with pytest.raises(IntegrationCredentialRequiredError):
            await service.refresh_resources(integration.id)

        assert integration.last_refreshed_at == DB_TIME
        assert integration.refresh_status == IntegrationRefreshStatus.ERROR

    @pytest.mark.asyncio
    async def test_failed_discovery_stamps_database_clock(self) -> None:
        """A discovery that reports failure persists ERROR with a database-clock stamp."""
        integration = _integration()
        session = _FakeSession(integration)
        service = _service(session)
        adapter = MagicMock()
        adapter.discover = AsyncMock(
            return_value=DiscoverResult(success=False, checked_at=DB_TIME, error="connection refused")
        )

        with _patch_adapter(adapter), _patch_settings():
            result = await service.refresh_resources(integration.id)

        assert integration.last_refreshed_at == DB_TIME
        assert result.refreshed_at == DB_TIME

    @pytest.mark.asyncio
    async def test_refresh_overwrites_future_dated_stamp(self) -> None:
        """A stamp dated past every worker's clock (skewed writer) is not trusted as recent.

        The refresh proceeds and replaces the bogus stamp with one from the
        database clock, so the integration re-enters normal scheduling.
        """
        integration = _integration()
        # Far enough in the future that a local-clock recency check would skip.
        integration.last_refreshed_at = datetime.now(UTC) + timedelta(hours=2)
        session = _FakeSession(integration)
        service = _service(session)
        adapter = MagicMock()
        adapter.discover = AsyncMock(return_value=DiscoverResult(success=True, checked_at=DB_TIME, discovered_tools=[]))

        with _patch_adapter(adapter), _patch_settings():
            result = await service.refresh_resources(integration.id, skip_if_recent=True)

        assert integration.last_refreshed_at == DB_TIME
        assert result.refreshed_at == DB_TIME

    def test_recency_skip_honours_genuinely_recent_stamp(self) -> None:
        """A stamp within the recency window (per the passed clock) still skips."""
        integration = _integration()
        recent = DB_TIME - timedelta(seconds=30)
        integration.last_refreshed_at = recent

        skipped = IntegrationService._skip_if_recently_refreshed(integration, 60, DB_TIME)

        assert skipped is not None
        assert skipped.refreshed_at == recent

    def test_recency_skip_rejects_future_dated_stamp(self) -> None:
        """A stamp dated after the authoritative clock is not evidence of a recent refresh."""
        integration = _integration()
        integration.last_refreshed_at = DB_TIME + timedelta(hours=1)

        assert IntegrationService._skip_if_recently_refreshed(integration, 60, DB_TIME) is None
