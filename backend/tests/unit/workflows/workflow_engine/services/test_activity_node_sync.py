"""Tests for loop-body discovery used by activity synchronization."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from syntara.workflow_core.models import NodeType
from syntara.workflow_runtime.engines.temporal.services.activity_node_sync import ActivityNodeSyncMixin
from syntara.workflow_runtime.engines.temporal.services.activity_sync_types import ExecutionMonitorMetadata
from syntara.workflows.models.activity_execution import ActivityExecution, ActivityStatus


def test_nested_loop_complete_edge_remains_in_outer_body() -> None:
    definition = {
        "triggers": [],
        "nodes": [
            {"id": "outer", "type": NodeType.LOOP},
            {"id": "inner", "type": NodeType.LOOP},
            {"id": "inner-body", "type": "script_python"},
            {"id": "tail", "type": "script_python"},
        ],
        "edges": [
            {"from": "outer", "from_port": "iterate", "to": "inner"},
            {"from": "inner", "from_port": "iterate", "to": "inner-body"},
            {"from": "inner-body", "to": "inner"},
            {"from": "inner", "from_port": "complete", "to": "tail"},
            {"from": "tail", "to": "outer"},
        ],
    }

    assert ActivityNodeSyncMixin._extract_loop_body_activity_ids(definition) == {"inner-body", "tail"}


class _NodeSyncHarness(ActivityNodeSyncMixin):
    """Minimal host for the mixin, with a controllable session factory."""

    def __init__(self, activities: list[ActivityExecution]) -> None:
        session = AsyncMock()
        session.exec = AsyncMock(return_value=Mock(all=Mock(return_value=activities)))

        @asynccontextmanager
        async def session_factory() -> AsyncIterator[Any]:
            yield session

        self.session_factory = session_factory
        self._publish_activity_patches = AsyncMock()
        self._loop_body_activity_ids_by_version = {}


class TestSyncNodesToTerminalStatus:
    """Tests for _sync_nodes_to_terminal_status."""

    @pytest.mark.asyncio
    async def test_terminal_sync_clamps_clock_skewed_started_at(self) -> None:
        """A stored start stamped later than the sync clock is clamped to it.

        A describe-probed start can carry a clock-skewed stamp from a monitor on
        a fast host. Marking skipped/failed nodes stamps completed_at from this
        host's clock; leaving the skewed start above it would break the row's
        timestamp-ordering constraint and reject the whole terminal sync.
        """
        execution_id = uuid4()
        skewed_started_at = datetime.now(UTC) + timedelta(days=1)

        activity = ActivityExecution(
            id=uuid4(),
            execution_id=execution_id,
            activity_name="task-1",
            node_type="script_python",
            temporal_activity_id="temporal-task-1",
            status=ActivityStatus.RUNNING,
            started_at=skewed_started_at,
        )

        harness = _NodeSyncHarness([activity])
        metadata = ExecutionMonitorMetadata(
            execution_id=execution_id,
            last_processed_event_id=0,
            activity_definitions_map={},
            activity_index_map={},
            pending_activity_updates={},
        )

        await harness._sync_nodes_to_terminal_status(metadata, ["task-1"], ActivityStatus.SKIPPED)

        assert activity.status == ActivityStatus.SKIPPED
        assert activity.completed_at is not None
        assert activity.completed_at <= datetime.now(UTC)
        assert activity.started_at == activity.completed_at
