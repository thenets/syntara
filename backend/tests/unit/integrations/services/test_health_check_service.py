"""Unit tests for the health-check batch selection (no database).

Covers the scheduling-clock contract of ``run_health_checks``: due-ness is
judged against the database clock, so a worker with a skewed local clock
cannot postpone checks for other workers, and a stamp dated in the future
(a legacy write from a fast clock) still selects the row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from syntara.integrations.adapters.protocol import ValidateResult
from syntara.integrations.services import health_check

DB_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
INTERVAL = timedelta(minutes=5)
BATCH_SIZE = 10


class _BatchResult:
    """Result wrapper mimicking what ``session.exec`` returns for the batch query."""

    def __init__(self, rows: list[UUID]) -> None:
        self._rows = rows

    def all(self) -> list[UUID]:
        return list(self._rows)


class _FakeSession:
    """Answers the database-clock query and the due-batch query."""

    def __init__(self, db_time: datetime, batch_rows: list[UUID]) -> None:
        self._db_time = db_time
        self._batch_rows = batch_rows
        self.statements: list[Any] = []

    async def scalar(self, statement: object) -> datetime:
        self.statements.append(statement)
        return self._db_time

    async def exec(self, statement: object) -> _BatchResult:
        self.statements.append(statement)
        return _BatchResult(self._batch_rows)


class _SessionFactory:
    """Stands in for ``AsyncSessionLocal`` as an async context manager factory."""

    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    def __call__(self) -> _SessionFactory:
        return self

    async def __aenter__(self) -> _FakeSession:
        return self._session

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class _SettingsStub:
    def __init__(self, values: dict[str, int]) -> None:
        self._values = values

    async def get(self, key: str) -> int:
        return self._values[key]


def _patch_worker(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> MagicMock:
    """Patch every module dependency of run_health_checks that is not the batch query."""
    monkeypatch.setattr(health_check, "AsyncSessionLocal", _SessionFactory(session))
    monkeypatch.setattr(
        health_check,
        "get_runtime_settings",
        lambda: _SettingsStub(
            {
                "integrations.health_check_interval_seconds": int(INTERVAL.total_seconds()),
                "integrations.health_check_batch_size": BATCH_SIZE,
            }
        ),
    )
    monkeypatch.setattr(health_check, "get_settings", lambda: SimpleNamespace(service_identity="worker"))
    monkeypatch.setattr(health_check, "make_service_user", lambda _identity: object())
    monkeypatch.setattr(health_check, "create_secret_service", lambda _session: object())
    service = MagicMock()
    service.validate_integration = AsyncMock(return_value=ValidateResult(success=True, checked_at=DB_NOW))
    monkeypatch.setattr(health_check, "IntegrationService", MagicMock(return_value=service))
    return service


def _batch_statement(session: _FakeSession) -> object:
    """Return the captured due-batch query (as opposed to the clock query)."""
    return next(statement for statement in session.statements if "FROM integrations" in str(statement))


class TestRunHealthChecksClock:
    """The database clock, not the worker clock, decides which integrations are due."""

    @pytest.mark.asyncio
    async def test_due_batch_reads_the_database_clock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        session = _FakeSession(DB_NOW, [])
        _patch_worker(monkeypatch, session)

        report = await health_check.run_health_checks()

        assert report.checked == 0
        # The authoritative clock was read through the session before selecting.
        assert any("now()" in str(statement) for statement in session.statements)
        # Both time bounds in the due predicate come from the database clock.
        params = _batch_statement(session).compile().params
        clock_bounds = {value for value in params.values() if isinstance(value, datetime)}
        assert clock_bounds == {DB_NOW, DB_NOW - INTERVAL}

    @pytest.mark.asyncio
    async def test_due_batch_selects_future_dated_stamps(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An integration stamped in the future by a skewed clock is picked up as due."""
        integration_id = uuid4()
        session = _FakeSession(DB_NOW, [integration_id])
        service = _patch_worker(monkeypatch, session)

        report = await health_check.run_health_checks()

        assert report.checked == 1
        assert service.validate_integration.await_args.args == (integration_id,)
        sql = str(_batch_statement(session).compile())
        # The predicate re-checks rows stamped after "now" instead of treating
        # a bogus future stamp as freshly validated.
        assert "last_validated_at >" in sql
