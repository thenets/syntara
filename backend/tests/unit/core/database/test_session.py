"""Unit tests for database session engine configuration."""

import importlib
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import event

from syntara.audit.emitter import AuditActorContext, actor_context_var
from syntara.core.config import base as config_module
from syntara.core.database import session as session_module
from syntara.core.models.principal import PrincipalType


@pytest.mark.asyncio
async def test_engine_pool_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Engine pool settings should reflect configured values."""
    monkeypatch.setenv("APP_DB_POOL_SIZE", "25")
    monkeypatch.setenv("APP_DB_MAX_OVERFLOW", "7")
    monkeypatch.setenv("APP_DB_POOL_TIMEOUT_SECONDS", "45")

    try:
        # Ensure no old engine remains alive before reloading module-level engine.
        await session_module.engine.dispose()
        config_module.get_settings.cache_clear()

        reloaded_session_module = importlib.reload(session_module)
        pool = reloaded_session_module.engine.sync_engine.pool

        assert pool.size() == 25
        assert pool.timeout() == 45
        assert pool._max_overflow == 7
    finally:
        await session_module.engine.dispose()
        monkeypatch.undo()
        config_module.get_settings.cache_clear()
        importlib.reload(session_module)


def test_after_begin_listener_registered() -> None:
    """The audit-context listener must be registered on the session factory.

    Core DML (bulk UPDATE/DELETE) and database cascade deletes bypass the
    ORM ``before_flush`` hook, so the audit context must also be bound when
    the transaction begins.
    """
    target = session_module.AsyncSession.sync_session_class
    assert event.contains(target, "after_begin", session_module.set_audit_context_on_begin)


def test_set_audit_context_on_begin_emits_actor_variables() -> None:
    """Beginning a transaction must push the actor onto the connection."""
    actor = AuditActorContext(
        actor_id=uuid4(),
        actor_username="alice",
        actor_type=PrincipalType.USER,
    )
    token = actor_context_var.set(actor)
    try:
        connection = MagicMock()
        session_module.set_audit_context_on_begin(MagicMock(), MagicMock(), connection)
    finally:
        actor_context_var.reset(token)

    executed = [call.args[0].text for call in connection.execute.call_args_list]
    assert f"SET LOCAL app.actor_id = '{actor.actor_id}'" in executed
    assert "SET LOCAL app.actor_username = 'alice'" in executed
    assert f"SET LOCAL app.actor_type = '{PrincipalType.USER.value}'" in executed


def test_set_audit_context_on_begin_noop_without_actor() -> None:
    """Without audit context no statements may be executed (no extra round trips)."""
    connection = MagicMock()
    session_module.set_audit_context_on_begin(MagicMock(), MagicMock(), connection)
    connection.execute.assert_not_called()
