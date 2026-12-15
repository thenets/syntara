"""Unit tests for the /healthz/ready dependency probes.

Exercises the readiness endpoint through the ASGI stack with the database
and Redis dependencies replaced by fakes, so no backing service is needed.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Self
from unittest.mock import MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Iterator


class _FakeDbSession:
    """Stands in for a pooled session so the database probe succeeds."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        return None

    async def exec(self, *_args: object, **_kwargs: object) -> MagicMock:
        return MagicMock()


class _FakeRedis:
    """Stands in for a redis.asyncio client bound to a controllable server."""

    def __init__(self, *, error: Exception | None = None, hang: bool = False) -> None:
        self._error = error
        self._hang = hang
        self.ping_calls = 0
        self.closed = False

    async def ping(self) -> None:
        self.ping_calls += 1
        if self._hang:
            await asyncio.sleep(60)
        if self._error is not None:
            raise self._error

    async def aclose(self) -> None:
        self.closed = True


@contextmanager
def _ready_client(
    *, redis_error: Exception | None = None, redis_hang: bool = False
) -> Iterator[tuple[TestClient, _FakeRedis]]:
    """Serve /healthz/ready with faked database and Redis dependencies."""
    import syntara.api.main as main_module

    fake_redis = _FakeRedis(error=redis_error, hang=redis_hang)
    with (
        patch.object(main_module, "_db_probe_cache", None),
        patch.object(main_module, "_redis_probe_cache", None),
        patch.object(main_module, "AsyncSessionLocal", lambda: _FakeDbSession()),
        patch("redis.asyncio.Redis", lambda *_args, **_kwargs: fake_redis),
    ):
        yield TestClient(main_module.app, raise_server_exceptions=False), fake_redis


class TestReadinessRedisProbe:
    """/healthz/ready must fail when Redis, a hard dependency, is unreachable."""

    def test_reports_ready_when_redis_answers(self) -> None:
        with _ready_client() as (client, fake_redis):
            resp = client.get("/healthz/ready")

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"
        assert body["checks"]["database"] == "ok"
        assert fake_redis.ping_calls == 1, "a ready response must come from a real Redis probe"

    def test_returns_503_when_redis_unreachable(self) -> None:
        """A Redis outage must drop the pod out of the Service endpoints."""
        with _ready_client(redis_error=RedisConnectionError("connection refused")) as (client, _fake_redis):
            resp = client.get("/healthz/ready")

        assert resp.status_code == 503
        body = resp.json()
        assert body["detail"] == "Redis is unreachable"
        assert body["title"] == "Service Unavailable"

    def test_fails_fast_when_redis_hangs(self) -> None:
        """A slow-but-alive Redis must not outlive the probe that started it."""
        import syntara.api.main as main_module

        with (
            _ready_client(redis_hang=True) as (client, _fake_redis),
            patch.object(main_module, "REDIS_PROBE_TIMEOUT_SECONDS", 0.05),
        ):
            start = time.monotonic()
            resp = client.get("/healthz/ready")
            elapsed = time.monotonic() - start

        assert resp.status_code == 503
        assert "did not complete" in resp.json()["detail"]
        assert elapsed < 5, f"probe took {elapsed:.1f}s; it must fail fast rather than hang"

    def test_closes_the_probe_connection(self) -> None:
        """The probe must release its connection on both success and failure."""
        with _ready_client() as (client, fake_redis):
            resp = client.get("/healthz/ready")
            assert resp.status_code == 200
            assert fake_redis.closed, "connection stayed open after a successful probe"

        with _ready_client(redis_error=RedisConnectionError("connection refused")) as (client, fake_redis):
            resp = client.get("/healthz/ready")
            assert resp.status_code == 503
            assert fake_redis.closed, "connection stayed open after a failed probe"

    def test_repeat_probes_within_ttl_ping_redis_once(self) -> None:
        """The memoised outcome must collapse a burst of probes into one PING."""
        with _ready_client() as (client, fake_redis):
            first = client.get("/healthz/ready")
            second = client.get("/healthz/ready")

        assert first.status_code == second.status_code == 200
        assert fake_redis.ping_calls == 1, f"expected one Redis PING across two probes, got {fake_redis.ping_calls}"

    def test_failures_are_cached_too(self) -> None:
        """An outage must not turn every probe into another failing connection."""
        with _ready_client(redis_error=RedisConnectionError("connection refused")) as (client, fake_redis):
            first = client.get("/healthz/ready")
            second = client.get("/healthz/ready")

        assert first.status_code == second.status_code == 503
        assert first.json()["detail"] == second.json()["detail"] == "Redis is unreachable"
        assert fake_redis.ping_calls == 1, f"expected the failure to be cached, got {fake_redis.ping_calls} attempts"


def test_liveness_still_reports_alive_when_redis_is_down() -> None:
    """Liveness deliberately checks no backing service, Redis included.

    Liveness failures restart the container, so a Redis outage must never
    fail them — that belongs to readiness.
    """
    with _ready_client(redis_error=RedisConnectionError("connection refused")) as (client, _fake_redis):
        resp = client.get("/healthz/live")

    assert resp.status_code == 200
    assert resp.json()["status"] == "alive"
