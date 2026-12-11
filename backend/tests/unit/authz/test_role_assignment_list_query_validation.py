"""Unit tests for list query validation on the role-assignment API.

Covers unknown query parameters, unsupported bracket operators, malformed
filter values and unknown sort fields on GET /role_assignments, plus the
valid filters and sorts that must keep working.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.testclient import TestClient

from syntara.auth import get_current_user
from syntara.authz.role_assignment_router import router as role_assignment_router
from syntara.core.database.session import get_db
from syntara.core.exception_registry import register_exceptions
from syntara.core.models import User

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_FAKE_PW_HASH = "fake-pw-hash-for-tests"


def _make_user() -> User:
    """Build a lightweight user for dependency overrides — no DB involved."""
    return User(
        id=uuid4(),
        username="list-validation",
        email="list-validation@example.com",
        first_name="List",
        password_hash=_FAKE_PW_HASH,
        is_enabled=True,
    )


def _make_session() -> AsyncMock:
    """Build a mock session returning empty result sets for any query."""
    session = AsyncMock(spec=AsyncSession)
    exec_result = MagicMock()
    exec_result.all.return_value = []
    exec_result.first.return_value = None
    exec_result.one.return_value = 0
    session.exec = AsyncMock(return_value=exec_result)
    return session


def _make_client() -> tuple[TestClient, AsyncMock]:
    """Expose the role-assignment list endpoint without a database."""
    app = FastAPI()
    app.include_router(role_assignment_router, prefix="/api/v1")

    session = _make_session()
    user = _make_user()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: session

    async def mark_cert_authenticated(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Skips authz evaluation; the endpoint only needs service-level logic.
        request.state.is_cert_authenticated = True
        return await call_next(request)

    app.middleware("http")(mark_cert_authenticated)
    register_exceptions(app)
    return TestClient(app), session


def _executed_statement(session: AsyncMock) -> str:
    """Return the SQL of the last statement executed on the mock session."""
    assert session.exec.call_args is not None
    return str(session.exec.call_args.args[0])


def test_rejects_unknown_query_parameter() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/role_assignments", params={"bogus": "1"})
    assert resp.status_code == 422
    assert "Unknown query parameter" in resp.text
    assert "bogus" in resp.text


def test_rejects_unknown_sort_field() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/role_assignments", params={"sort": "bogus"})
    assert resp.status_code == 422
    assert "Invalid sort field" in resp.text


def test_rejects_unsupported_bracket_operator() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/role_assignments", params={"role_name[icontains]": "adm"})
    assert resp.status_code == 422
    assert "role_name[icontains]" in resp.text


def test_rejects_malformed_datetime_filter_value() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/role_assignments", params={"created_at[gt]": "notadate"})
    assert resp.status_code == 422
    assert "Invalid datetime format" in resp.text


def test_keeps_valid_typed_filters_and_sort() -> None:
    client, session = _make_client()
    resp = client.get(
        "/api/v1/role_assignments",
        params={
            "role_name": "admin",
            "scope": "system",
            "principal_type": "user",
            "sort": "-principal_name",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["resources"] == []
    sql = _executed_statement(session)
    assert "coalesce" in sql
    assert "DESC" in sql


def test_keeps_contains_filters() -> None:
    client, session = _make_client()
    resp = client.get(
        "/api/v1/role_assignments",
        params={
            "role_name[contains]": "admin",
            "principal_name[contains]": "alice",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["resources"] == []
    session_exec_args = session.exec.call_args
    assert session_exec_args is not None
    compiled_params = str(session_exec_args.args[0].compile().params.values())
    assert "%admin%" in compiled_params
    assert "%alice%" in compiled_params


def test_applies_valid_datetime_filter() -> None:
    client, session = _make_client()
    resp = client.get("/api/v1/role_assignments", params={"created_at[gt]": "2024-01-01T00:00:00Z"})
    assert resp.status_code == 200
    assert resp.json()["resources"] == []
    sql = _executed_statement(session)
    assert re.search(r"created_at\s*>\s*[?:]", sql)
