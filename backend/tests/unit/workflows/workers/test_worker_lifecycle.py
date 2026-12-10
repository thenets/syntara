"""Unit tests for the shared Temporal worker process lifecycle.

Tests that ``run_worker`` stops the process when the worker's polling task
dies on its own, instead of idling forever while appearing healthy to
container health checks.

These tests are synchronous on purpose: ``run_worker`` installs loop-level
signal handlers and must run under its own ``asyncio.run`` event loop.
"""

import asyncio
import os
import signal
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_LIFECYCLE = "syntara.workflow_runtime.workers.worker_lifecycle"


class _StubWorkerService:
    """Minimal stand-in for TemporalWorkerService's failure observation API."""

    def __init__(self) -> None:
        self._failed = asyncio.Event()

    async def wait_until_failed(self) -> None:
        """Wait until the polling task is flagged dead by the test."""
        await self._failed.wait()


def _enter_lifecycle_patches(stack: ExitStack) -> None:
    """Patch out the external systems run_worker touches (settings, handlers, metrics)."""
    for context in (
        patch(f"{_LIFECYCLE}.set_runtime_settings"),
        patch(f"{_LIFECYCLE}.apply_runtime_log_level", new_callable=AsyncMock),
        patch(
            f"{_LIFECYCLE}.get_runtime_settings",
            # start_watching() is called without await in run_worker.
            return_value=MagicMock(stop_watching=AsyncMock()),
        ),
        patch(f"{_LIFECYCLE}.discover_and_register_all_handlers"),
        patch(f"{_LIFECYCLE}.stop_worker", new_callable=AsyncMock),
        patch(f"{_LIFECYCLE}.prometheus_client.start_http_server"),
    ):
        stack.enter_context(context)


class TestRunWorkerLifecycle:
    """run_worker must react to both shutdown signals and worker death."""

    def test_run_worker_exits_nonzero_when_worker_task_dies(self) -> None:
        """A dead polling task makes run_worker exit the process non-zero."""
        from syntara.workflow_runtime.workers.worker_lifecycle import run_worker

        stub_service = _StubWorkerService()

        async def _start() -> _StubWorkerService:
            async def _fail_soon() -> None:
                await asyncio.sleep(0.01)
                stub_service._failed.set()

            # Simulate the polling task dying shortly after startup.
            _failer = asyncio.create_task(_fail_soon())
            assert _failer is not None
            return stub_service

        with ExitStack() as stack:
            _enter_lifecycle_patches(stack)
            with pytest.raises(SystemExit) as exc_info:
                asyncio.run(asyncio.wait_for(run_worker(_start, worker_name="test-worker"), timeout=5.0))

        assert exc_info.value.code == 1

    def test_run_worker_shuts_down_cleanly_on_signal(self) -> None:
        """A shutdown signal completes the lifecycle without a failure exit."""
        from syntara.workflow_runtime.workers.worker_lifecycle import run_worker

        stub_service = _StubWorkerService()

        async def _start() -> _StubWorkerService:
            # Trigger the SIGTERM handler that run_worker registered.
            asyncio.get_running_loop().call_later(0.01, os.kill, os.getpid(), signal.SIGTERM)
            return stub_service

        with ExitStack() as stack:
            _enter_lifecycle_patches(stack)
            # No SystemExit: a signal-driven shutdown must complete normally.
            asyncio.run(asyncio.wait_for(run_worker(_start, worker_name="test-worker"), timeout=5.0))
