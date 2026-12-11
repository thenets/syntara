"""Tests for invocation creation when the workflow runtime is unavailable.

Accepting an invocation while the Temporal-backed workflow runtime is down
answers 202 with a record that can never leave "created": the execution is
persisted with a stub workflow id that no worker will pick up. These tests
pin the fail-fast contract — creation must reject the request with a
service-unavailable error instead of accepting work it cannot run.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from syntara.auth import get_current_user
from syntara.core.database.session import get_db
from syntara.core.exception_registry import register_exceptions
from syntara.invocations.router import (
    _invocation_perm_create_json,
    create_invocation,
    create_invocation_chat,
    router,
)
from syntara.workflows.exceptions import TemporalUnavailableError
from syntara.workflows.executions_router import get_temporal_execution_service

_PROJECT_ID = "00000000-0000-0000-0000-000000000000"


def _make_service(temporal_service: object) -> AsyncMock:
    """Build an InvocationService double with the given temporal service."""
    service = AsyncMock()
    service.temporal_service = temporal_service
    return service


def _make_request() -> MagicMock:
    request = MagicMock()
    request.state.is_cert_authenticated = False
    return request


def _make_body() -> MagicMock:
    body = MagicMock()
    body.prompt = "deploy the app"
    body.session_id = "sess-001"
    body.project_id = _PROJECT_ID
    body.context_data = {}
    return body


def _make_client() -> TestClient:
    """Build a test app answering 503 for creation without a workflow runtime."""
    app = FastAPI()
    register_exceptions(app)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: MagicMock()
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    app.dependency_overrides[_invocation_perm_create_json] = lambda: None
    app.dependency_overrides[get_temporal_execution_service] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


async def test_json_creation_raises_when_temporal_service_is_none() -> None:
    service = _make_service(None)

    with pytest.raises(TemporalUnavailableError):
        await create_invocation(
            request=_make_request(),
            request_body=_make_body(),
            service=service,
        )

    service.create_invocation.assert_not_awaited()


async def test_multipart_creation_raises_when_temporal_service_is_none() -> None:
    service = _make_service(None)
    form = MagicMock()
    form.prompt = "deploy the app"
    form.session_id = "sess-001"
    form.context_data = None
    form.project_id = _PROJECT_ID
    form.files = None

    with pytest.raises(TemporalUnavailableError):
        await create_invocation_chat(
            request=_make_request(),
            service=service,
            form=form,
        )

    service.create_invocation.assert_not_awaited()


async def test_creation_proceeds_when_temporal_service_is_available() -> None:
    service = _make_service(MagicMock())

    await create_invocation(
        request=_make_request(),
        request_body=_make_body(),
        service=service,
    )

    service.create_invocation.assert_awaited_once()


def test_json_endpoint_returns_503_problem_response() -> None:
    response = _make_client().post(
        "/api/v1/invocations",
        json={
            "prompt": "deploy the app",
            "session_id": "sess-001",
            "project_id": _PROJECT_ID,
        },
    )

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")

    problem = response.json()
    assert problem["title"] == "Temporal Service Unavailable"
    assert problem["detail"] == "Temporal workflow service is currently unavailable"
    assert problem["code"] == "TEMPORAL_UNAVAILABLE"
    assert problem["retryable"] is True
