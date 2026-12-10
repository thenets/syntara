"""Unit tests for the execution streaming WebSocket handler idle-stop behavior."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from syntara.core.cache.stream import StreamClient
from syntara.workflows.models.execution import ExecutionStatus
from syntara.workflows.services.execution_streaming_service import (
    WebSocketStreamingHandler,
    get_execution_stream_id,
)

pytestmark = pytest.mark.unit

EXECUTION_ID = uuid4()


def _mock_db_session_factory(handler: WebSocketStreamingHandler, execution: object) -> None:
    """Point the handler's session factory at a mocked session returning execution."""
    mock_session = AsyncMock()
    mock_result = MagicMock()  # scalar_one_or_none is sync
    mock_result.scalar_one_or_none.return_value = execution
    mock_session.execute.return_value = mock_result

    mock_cm = AsyncMock()
    mock_cm.__aenter__.return_value = mock_session
    mock_cm.__aexit__.return_value = None

    handler._session_factory = MagicMock(return_value=mock_cm)


def _make_handler_with_status(status: ExecutionStatus) -> WebSocketStreamingHandler:
    """Create a handler whose database lookup reports the given status."""
    handler = WebSocketStreamingHandler(session_factory=MagicMock())
    execution = MagicMock()
    execution.status = status
    _mock_db_session_factory(handler, execution)
    return handler


def _session_state() -> dict[str, Any]:
    return {"execution_id": EXECUTION_ID, "execution_status": ExecutionStatus.RUNNING}


class TestGetOnIdle:
    """Test the idle callback that re-checks execution status during streaming."""

    def test_get_on_idle_returns_callback(self) -> None:
        """get_on_idle must return an async callable for execution streams."""
        handler = WebSocketStreamingHandler(session_factory=MagicMock())
        on_idle = handler.get_on_idle(_session_state(), MagicMock())
        assert on_idle is not None
        assert callable(on_idle)

    async def test_on_idle_falsy_while_execution_running(self) -> None:
        """on_idle must not stop the stream while the execution is not terminal."""
        handler = _make_handler_with_status(ExecutionStatus.RUNNING)
        on_idle = handler.get_on_idle(_session_state(), MagicMock())
        assert on_idle is not None

        assert not await on_idle()
        assert not await on_idle()

    async def test_on_idle_falsy_while_execution_paused(self) -> None:
        """on_idle must not stop the stream for a paused (non-terminal) execution."""
        handler = _make_handler_with_status(ExecutionStatus.PAUSED)
        on_idle = handler.get_on_idle(_session_state(), MagicMock())
        assert on_idle is not None

        assert not await on_idle()

    async def test_on_idle_requires_confirmed_terminal_status(self) -> None:
        """A single terminal observation must not stop the stream immediately.

        The end-of-stream marker is published right after the terminal status
        is committed, so the first observation only arms the check. The stream
        stops once a second idle check confirms the terminal status.
        """
        handler = _make_handler_with_status(ExecutionStatus.COMPLETED)
        on_idle = handler.get_on_idle(_session_state(), MagicMock())
        assert on_idle is not None

        assert not await on_idle()
        assert await on_idle()

    @pytest.mark.parametrize(
        "status",
        [
            ExecutionStatus.COMPLETED,
            ExecutionStatus.COMPLETED_WITH_ERRORS,
            ExecutionStatus.FAILED,
            ExecutionStatus.CANCELLED,
        ],
    )
    async def test_on_idle_stops_on_terminal_status(self, status: ExecutionStatus) -> None:
        """on_idle must stop the stream once a terminal status is confirmed."""
        handler = _make_handler_with_status(status)
        on_idle = handler.get_on_idle(_session_state(), MagicMock())
        assert on_idle is not None

        assert not await on_idle()
        assert await on_idle()

    async def test_on_idle_terminal_observation_can_still_be_revoked(self) -> None:
        """A non-terminal observation after a terminal one must reset the check."""
        handler = WebSocketStreamingHandler(session_factory=MagicMock())
        with patch.object(
            handler,
            "_check_execution_exists",
            AsyncMock(
                side_effect=[
                    ExecutionStatus.COMPLETED,
                    ExecutionStatus.RUNNING,
                    ExecutionStatus.COMPLETED,
                    ExecutionStatus.COMPLETED,
                ]
            ),
        ):
            on_idle = handler.get_on_idle(_session_state(), MagicMock())
            assert on_idle is not None

            assert not await on_idle()  # terminal observed, arm the check
            assert not await on_idle()  # running again, disarm
            assert not await on_idle()  # terminal observed, arm again
            assert await on_idle()  # confirmed, stop

    async def test_on_idle_survives_status_check_failure(self) -> None:
        """A failing status check must not raise nor stop the stream."""
        handler = WebSocketStreamingHandler(session_factory=MagicMock())
        with patch.object(handler, "_check_execution_exists", AsyncMock(side_effect=RuntimeError("db down"))):
            on_idle = handler.get_on_idle(_session_state(), MagicMock())
            assert on_idle is not None

            assert not await on_idle()
            assert not await on_idle()


class TestReadLoopTermination:
    """Test that the event read loop terminates when the end marker is lost."""

    async def test_read_loop_terminates_when_end_marker_is_lost(self) -> None:
        """The read loop must stop on terminal database status, not just the marker.

        Simulates a lost end-of-stream marker: the stream key still exists
        (empty XREAD results, not a missing key), the terminal-status snapshot
        is never published to the stream, and the database already reports the
        execution as completed. The read loop must terminate on its own.
        """
        handler = _make_handler_with_status(ExecutionStatus.COMPLETED)
        stream_id = get_execution_stream_id(EXECUTION_ID)

        with patch("syntara.core.cache.base.redis.Redis") as mock_redis:
            mock_client = AsyncMock()
            mock_redis.return_value = mock_client

            xread_calls = 0

            async def xread_side_effect(*_a: object, **_kw: object) -> list[object]:
                nonlocal xread_calls
                xread_calls += 1
                # Keep the marker from ever arriving naturally. A late marker
                # after many quiet blocks stops a broken loop so the test
                # fails instead of hanging.
                if xread_calls > 10:
                    return [[stream_id, [[f"{xread_calls}-0", {"data": '{"type":"final_snapshot"}'}]]]]
                return []

            mock_client.xread = AsyncMock(side_effect=xread_side_effect)

            async with StreamClient() as client:
                on_idle = handler.get_on_idle(_session_state(), client)
                assert on_idle is not None

                events = []
                async for event in client.events(
                    stream_id,
                    start_id="0-0",
                    should_stop=lambda e: e.get("type") == "final_snapshot",
                    on_idle=on_idle,
                ):
                    events.append(event)

            # The loop terminated on the confirmed terminal status: no events
            # were yielded and the late marker was never reached.
            assert events == []
            assert xread_calls == 2
