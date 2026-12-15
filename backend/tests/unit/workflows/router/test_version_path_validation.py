"""Unit tests for the version path-parameter bounds on workflow version endpoints."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from syntara.auth import get_current_user
from syntara.core.models import User
from syntara.workflows.router import (
    _wf_perm_read,
    _wf_perm_update,
    get_workflow_service,
    router,
)

INT32_MAX = 2147483647


@pytest.fixture
def mock_service() -> AsyncMock:
    """Mock WorkflowService; the endpoints under test never reach a database."""
    return AsyncMock()


@pytest.fixture
def app(mock_service: AsyncMock) -> FastAPI:
    """Test app with the workflows router and all dependencies mocked."""
    test_app = FastAPI()

    async def override_service() -> AsyncMock:
        return mock_service

    async def override_permission() -> None:
        return None

    async def override_user() -> User:
        user = MagicMock(spec=User)
        user.id = uuid4()
        return user

    test_app.dependency_overrides[get_workflow_service] = override_service
    test_app.dependency_overrides[_wf_perm_read] = override_permission
    test_app.dependency_overrides[_wf_perm_update] = override_permission
    test_app.dependency_overrides[get_current_user] = override_user

    test_app.include_router(router)
    return test_app


async def _request(app: FastAPI, method: str, url: str, *, json: dict[str, object] | None = None) -> tuple[int, Any]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(method, url, json=json)
    return response.status_code, response.json()


def _path_params_error(detail: object) -> bool:
    """Return True when a validation error targets the version path parameter."""
    if not isinstance(detail, list):
        return False
    return any(isinstance(e, dict) and e.get("loc") == ["path", "version"] for e in detail)


class TestVersionPathBounds:
    """Values outside the int32 range must fail validation, not reach the database."""

    async def test_get_version_above_int32_max_returns_422(self, app: FastAPI) -> None:
        status_code, body = await _request(app, "GET", f"/workflows/{uuid4()}/versions/{INT32_MAX + 1}")
        assert status_code == 422
        assert _path_params_error(body["detail"])

    async def test_get_version_at_int32_max_passes_validation(self, app: FastAPI, mock_service: AsyncMock) -> None:
        """The upper bound itself is accepted and handled like any missing version (404)."""
        workflow_result = MagicMock()
        workflow_result.one_or_none.return_value = MagicMock()
        version_result = MagicMock()
        version_result.one_or_none.return_value = None
        mock_service.session.exec.side_effect = [workflow_result, version_result]

        status_code, body = await _request(app, "GET", f"/workflows/{uuid4()}/versions/{INT32_MAX}")

        assert status_code == 404
        assert f"Version {INT32_MAX} not found" in body["detail"]

    async def test_get_version_zero_returns_422(self, app: FastAPI) -> None:
        status_code, body = await _request(app, "GET", f"/workflows/{uuid4()}/versions/0")
        assert status_code == 422
        assert _path_params_error(body["detail"])

    async def test_get_version_negative_returns_422(self, app: FastAPI) -> None:
        status_code, body = await _request(app, "GET", f"/workflows/{uuid4()}/versions/-1")
        assert status_code == 422
        assert _path_params_error(body["detail"])

    async def test_patch_version_metadata_above_int32_max_returns_422(
        self, app: FastAPI, mock_service: AsyncMock
    ) -> None:
        status_code, body = await _request(app, "PATCH", f"/workflows/{uuid4()}/versions/{INT32_MAX + 1}", json={})
        assert status_code == 422
        assert _path_params_error(body["detail"])
        mock_service.update_version_metadata.assert_not_awaited()

    async def test_publish_version_above_int32_max_returns_422(self, app: FastAPI, mock_service: AsyncMock) -> None:
        status_code, body = await _request(
            app, "POST", f"/workflows/{uuid4()}/versions/{INT32_MAX + 1}/publish", json={}
        )
        assert status_code == 422
        assert _path_params_error(body["detail"])
        mock_service.publish_workflow_version.assert_not_awaited()

    async def test_restore_version_above_int32_max_returns_422(self, app: FastAPI, mock_service: AsyncMock) -> None:
        status_code, body = await _request(app, "POST", f"/workflows/{uuid4()}/versions/{INT32_MAX + 1}/restore")
        assert status_code == 422
        assert _path_params_error(body["detail"])
        mock_service.restore_workflow_version.assert_not_awaited()

    async def test_export_version_above_int32_max_returns_422(self, app: FastAPI, mock_service: AsyncMock) -> None:
        status_code, body = await _request(app, "GET", f"/workflows/{uuid4()}/versions/{INT32_MAX + 1}/export")
        assert status_code == 422
        assert _path_params_error(body["detail"])
        mock_service.get_version_for_export.assert_not_awaited()
