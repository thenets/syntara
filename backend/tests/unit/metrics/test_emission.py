"""Unit tests for the shared completion-metrics emission helpers.

Exercises ``emit_completion_metrics`` without a database: the session is a
mock whose query suspends like a real async DB call, so concurrent callers
interleave exactly as they do against a live database.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from prometheus_client import CollectorRegistry

if TYPE_CHECKING:
    from collections.abc import Iterator

from syntara.metrics.emission import emit_completion_metrics, reset_emission_trackers
from syntara.metrics.recorder import MetricsRecorder
from syntara.metrics.types import MetricType
from syntara.workflows.models.execution import ExecutionStatus


@pytest.fixture(autouse=True)
def _clean_trackers() -> Iterator[None]:
    """Isolate the process-global dedup set and counters per test."""
    reset_emission_trackers()
    yield
    reset_emission_trackers()


def _make_recorder() -> MetricsRecorder:
    """Fresh MetricsRecorder with an isolated Prometheus registry."""
    return MetricsRecorder(
        retention_seconds=3600,
        max_records=10_000,
        prometheus_registry=CollectorRegistry(),
    )


def _make_execution() -> MagicMock:
    """A terminal execution with plain attribute values (no ORM machinery)."""
    now = datetime.now(UTC)
    execution = MagicMock()
    execution.id = uuid4()
    execution.workflow_id = uuid4()
    execution.status = ExecutionStatus.COMPLETED
    execution.created_at = now - timedelta(seconds=5)
    execution.completed_at = now
    execution.workflow = None
    execution.inferred_retry_kind = None
    return execution


def _make_slow_session() -> MagicMock:
    """Fake AsyncSession whose exec() suspends before returning, like a DB query."""

    async def _slow_exec(*_args: object, **_kwargs: object) -> MagicMock:
        await asyncio.sleep(0)
        result = MagicMock()
        result.all.return_value = []
        return result

    session = MagicMock()
    session.exec = AsyncMock(side_effect=_slow_exec)
    return session


class TestEmitCompletionMetrics:
    """Tests for the shared ``emit_completion_metrics`` helper."""

    async def test_concurrent_calls_emit_exactly_once(self) -> None:
        """Readers racing on the same terminal execution must not double-emit."""
        recorder = _make_recorder()
        execution = _make_execution()
        session = _make_slow_session()

        results = await asyncio.gather(*(emit_completion_metrics(session, execution, recorder) for _ in range(8)))

        # Exactly one caller wins and emits; the rest skip.
        assert results.count(True) == 1
        assert results.count(False) == 7

        # Workflow completion metrics were recorded a single time.
        statuses = list(recorder.query(metric_types={MetricType.WORKFLOW_STATUS}))
        assert len(statuses) == 1
        durations = list(recorder.query(metric_types={MetricType.WORKFLOW_DURATION}))
        assert len(durations) == 1

        # Losers return before querying the activity table, so one query total.
        assert session.exec.await_count == 1

    async def test_repeat_call_after_completion_skips(self) -> None:
        """A later call for the same execution is a no-op."""
        recorder = _make_recorder()
        execution = _make_execution()
        session = _make_slow_session()

        first = await emit_completion_metrics(session, execution, recorder)
        second = await emit_completion_metrics(session, execution, recorder)

        assert first is True
        assert second is False
        statuses = list(recorder.query(metric_types={MetricType.WORKFLOW_STATUS}))
        assert len(statuses) == 1
