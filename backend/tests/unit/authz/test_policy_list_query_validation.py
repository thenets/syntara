"""Unit tests for list query validation on the policies API.

Covers unknown query parameters, unsupported bracket operators, malformed
filter values and unknown sort fields on GET /policies — including pages
served entirely from built-in policies, which never query the database —
plus the valid filters and sorts that must keep working.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from fastapi import FastAPI
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.testclient import TestClient

from syntara.auth import get_current_user
from syntara.authz.policy_router import router as policy_router
from syntara.core.database.session import get_db
from syntara.core.models import User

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
    """Expose the policies list endpoint without a database."""
    app = FastAPI()
    app.include_router(policy_router, prefix="/api/v1")

    session = _make_session()
    user = _make_user()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: session

    from syntara.core.exception_registry import register_exceptions

    register_exceptions(app)
    return TestClient(app), session


def test_rejects_unknown_query_parameter() -> None:
    """Default page is built-ins only (no DB query), so validation must not depend on it."""
    client, session = _make_client()
    resp = client.get("/api/v1/policies", params={"bogus": "1"})
    assert resp.status_code == 422
    assert "Unknown query parameter" in resp.text
    assert session.exec.call_args is None


def test_rejects_unknown_sort_field() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"sort": "bogus"})
    assert resp.status_code == 422
    assert "Invalid field" in resp.text


def test_rejects_unsupported_bracket_operator() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"name[icontains]": "adm"})
    assert resp.status_code == 422
    assert "Invalid operator" in resp.text


def test_rejects_unsupported_bracket_operator_on_builtins_page() -> None:
    """Built-in-only pages run no DB query, so operator checks must not depend on one."""
    client, session = _make_client()
    resp = client.get("/api/v1/policies", params={"scope[icontains]": "any"})
    assert resp.status_code == 422
    assert "Invalid operator" in resp.text
    assert session.exec.call_args is None


def test_rejects_malformed_datetime_filter_value() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"created_at[gt]": "notadate"})
    assert resp.status_code == 422
    assert "Invalid datetime format" in resp.text


def test_keeps_name_contains_filter() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"name[contains]": "workflow"})
    assert resp.status_code == 200
    names = [r["name"] for r in resp.json()["resources"]]
    assert names
    assert all("workflow" in name for name in names)


def test_keeps_valid_sort() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"sort": "name"})
    assert resp.status_code == 200
    names = [r["name"] for r in resp.json()["resources"]]
    assert len(names) > 1
    assert names == sorted(names)


def test_keeps_special_project_eligible_param() -> None:
    client, _session = _make_client()
    resp = client.get("/api/v1/policies", params={"project_eligible": "true"})
    assert resp.status_code == 200
    assert resp.json()["resources"]
