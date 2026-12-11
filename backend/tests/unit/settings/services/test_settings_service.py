"""Unit tests for SettingsService Core UPDATE audit-context propagation.

A Core ``sa_update`` bypasses the ORM ``before_flush`` hook that propagates
the actor context to Postgres session variables, so database audit triggers
would observe an empty actor. The service must therefore apply the audit
context explicitly before executing the statement.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from syntara.core.database import session as session_module
from syntara.settings.models.runtime_setting import RuntimeSetting, SettingValueType
from syntara.settings.services.settings_service import SettingsService

_KEY = "workflow_execution.max_parallel"


def _make_setting(version: int, value: int | None = None) -> RuntimeSetting:
    """Build a RuntimeSetting without touching a database."""
    return RuntimeSetting(
        key=_KEY,
        name="Max parallel executions",
        value=value,
        value_type=SettingValueType.INTEGER,
        category="workflow_execution",
        validation_schema=None,
        version=version,
    )


def _mock_session(updated: RuntimeSetting) -> MagicMock:
    """Build a mock AsyncSession whose EXEC results report a successful write."""
    session = MagicMock()
    exec_result = MagicMock()
    exec_result.rowcount = 1
    exec_result.one_or_none.return_value = updated
    session.exec = AsyncMock(return_value=exec_result)
    session.run_sync = AsyncMock()
    return session


async def test_apply_update_applies_audit_context_before_core_update() -> None:
    """The actor context must reach Postgres before the audit trigger fires."""
    session = _mock_session(_make_setting(version=4, value=5))
    service = SettingsService(session=session, user=MagicMock())

    await service._apply_update(
        key=_KEY,
        value=5,
        expected_version=3,
        current=_make_setting(version=3),
    )

    run_sync_calls = [call for call in session.mock_calls if call[0] == "run_sync"]
    assert run_sync_calls, "Core UPDATE must apply the audit context explicitly"
    assert run_sync_calls[0].args[0] is session_module.apply_audit_context

    exec_calls = [call for call in session.mock_calls if call[0] == "exec"]
    assert exec_calls, "the Core UPDATE statement must be executed"
    assert session.mock_calls.index(run_sync_calls[0]) < session.mock_calls.index(exec_calls[0])


async def test_apply_update_without_locking_still_applies_audit_context() -> None:
    """The unconditional (unlocked) update path must apply the audit context too."""
    session = _mock_session(_make_setting(version=4, value=5))
    service = SettingsService(session=session, user=MagicMock())

    await service._apply_update(
        key=_KEY,
        value=5,
        current=_make_setting(version=3),
    )

    run_sync_calls = [call for call in session.mock_calls if call[0] == "run_sync"]
    assert run_sync_calls
    assert run_sync_calls[0].args[0] is session_module.apply_audit_context
