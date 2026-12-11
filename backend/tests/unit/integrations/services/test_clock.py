"""Unit tests for the shared scheduling-clock helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from syntara.integrations.models import Integration
from syntara.integrations.services.clock import db_now, due_criterion

DB_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


class TestDbNow:
    """db_now reads the authoritative time through the session."""

    @pytest.mark.asyncio
    async def test_reads_clock_from_the_session(self) -> None:
        session = AsyncMock()
        session.scalar = AsyncMock(return_value=DB_NOW)

        assert await db_now(session) == DB_NOW

        (statement,) = session.scalar.call_args[0]
        assert "now()" in str(statement)

    @pytest.mark.asyncio
    async def test_normalises_naive_timestamp_to_utc(self) -> None:
        session = AsyncMock()
        session.scalar = AsyncMock(return_value=DB_NOW.replace(tzinfo=None))

        assert await db_now(session) == DB_NOW

    @pytest.mark.asyncio
    async def test_parses_text_timestamp(self) -> None:
        session = AsyncMock()
        session.scalar = AsyncMock(return_value=DB_NOW.isoformat(sep=" "))

        assert await db_now(session) == DB_NOW


class TestDueCriterion:
    """due_criterion decides which rows a scheduled re-check must pick up."""

    def test_selects_future_dated_stamps(self) -> None:
        """A stamp dated after "now" (skewed writer clock) is still due for a re-check."""
        criterion = due_criterion(Integration.last_validated_at, now=DB_NOW, interval=timedelta(minutes=5))
        compiled = criterion.compile()
        sql = str(compiled)

        # Never-stamped and stale rows are the ordinary due conditions...
        assert "last_validated_at IS NULL" in sql
        assert "last_validated_at <" in sql
        # ...and a future-dated stamp selects the row too, so the re-check
        # overwrites the bogus stamp instead of trusting it as fresh.
        assert "last_validated_at >" in sql
        # Both bounds come from the passed clock, never from a local one.
        assert set(compiled.params.values()) == {DB_NOW - timedelta(minutes=5), DB_NOW}
