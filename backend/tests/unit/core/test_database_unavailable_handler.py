"""Unit tests for the database-unavailable error handler.

When a request fails because the database cannot be reached, the API must
answer with 503 Service Unavailable (and a Retry-After hint) instead of the
generic 500 produced by the catch-all exception handler.
"""

import json
from unittest.mock import Mock

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.testclient import TestClient

from syntara.core.error_handlers import PROBLEM_TYPES, database_unavailable_handler


def _mock_request() -> Mock:
    request = Mock(spec=Request)
    request.url = "https://api.example.com/api/v1/workflows"
    return request


class TestDatabaseUnavailableHandler:
    """Test suite for database_unavailable_handler."""

    def test_operational_error_returns_503(self) -> None:
        """Connection failures raised as OperationalError map to 503."""
        exc = OperationalError("SELECT 1", {}, Exception("connection refused"))
        response = database_unavailable_handler(_mock_request(), exc)

        assert isinstance(response, JSONResponse)
        assert response.status_code == 503
        assert response.media_type == "application/problem+json"

    def test_connection_refused_returns_503(self) -> None:
        """Raw connection-refused failures (asyncpg) map to 503 too."""
        exc = ConnectionRefusedError("connection refused")
        response = database_unavailable_handler(_mock_request(), exc)

        assert response.status_code == 503

    def test_response_body(self) -> None:
        """The body is an RFC 9457 problem document for a DB outage."""
        exc = OperationalError("SELECT 1", {}, Exception("connection refused"))
        response = database_unavailable_handler(_mock_request(), exc)

        data = json.loads(bytes(response.body).decode())
        assert data["type"] == PROBLEM_TYPES["service_unavailable"]
        assert data["title"] == "Service Unavailable"
        assert data["code"] == "DATABASE_UNAVAILABLE"
        assert data["retryable"] is True
        assert data["instance"] == "https://api.example.com/api/v1/workflows"

    def test_does_not_expose_exception_details(self) -> None:
        """Driver-level error details are not exposed to clients."""
        exc = OperationalError("SELECT secret FROM tokens", {}, Exception("host=10.0.0.5 refused"))
        response = database_unavailable_handler(_mock_request(), exc)

        data = json.loads(bytes(response.body).decode())
        assert "10.0.0.5" not in data["detail"]
        assert "SELECT secret" not in data["detail"]

    def test_retry_after_header(self) -> None:
        """A Retry-After header tells clients when to try again."""
        exc = OperationalError("SELECT 1", {}, Exception("connection refused"))
        response = database_unavailable_handler(_mock_request(), exc)

        assert "retry-after" in response.headers
        assert int(response.headers["retry-after"]) > 0

    def test_app_returns_503_for_db_outage(self) -> None:
        """The real app turns a DB connection failure into 503, not 500."""
        from syntara.api.main import app

        test_path = "/api/v1/unit-test-db-outage"

        @app.get(test_path, include_in_schema=False)
        async def raise_db_error() -> dict[str, str]:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))  # noqa: EM101, TRY003

        route = app.router.routes[-1]
        try:
            client = TestClient(app, raise_server_exceptions=False)
            response = client.get(test_path)
        finally:
            app.router.routes.remove(route)

        assert response.status_code == 503
        assert response.headers["retry-after"].isdigit()
        data = response.json()
        assert data["code"] == "DATABASE_UNAVAILABLE"
        assert data["retryable"] is True

    def test_app_returns_503_for_connection_refused(self) -> None:
        """The real app turns a raw connection refusal into 503, not 500."""
        from syntara.api.main import app

        test_path = "/api/v1/unit-test-connection-refused"

        @app.get(test_path, include_in_schema=False)
        async def raise_connection_refused() -> dict[str, str]:
            raise ConnectionRefusedError("connection refused")  # noqa: EM101, TRY003

        route = app.router.routes[-1]
        try:
            client = TestClient(app, raise_server_exceptions=False)
            response = client.get(test_path)
        finally:
            app.router.routes.remove(route)

        assert response.status_code == 503
        assert response.json()["code"] == "DATABASE_UNAVAILABLE"
