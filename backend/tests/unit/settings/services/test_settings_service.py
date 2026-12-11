"""Unit tests for SettingsService.bulk_update row-lock ordering.

Concurrent bulk updates must issue their per-key UPDATE statements in a
deterministic (sorted by key) order so every transaction acquires row locks
in the same order and cannot deadlock, while the response keeps the
caller's ordering.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from syntara.settings.models.api_models import RuntimeSettingRead, SettingBulkUpdateItem
from syntara.settings.models.runtime_setting import RuntimeSetting, SettingCategory, SettingValueType
from syntara.settings.services.settings_service import SettingsService, setting_to_read


def _make_setting(key: str) -> RuntimeSetting:
    """Build an in-memory RuntimeSetting (no database involved)."""
    return RuntimeSetting(
        name=f"Test {key}",
        key=key,
        category=SettingCategory.SYSTEM.value,
        value_type=SettingValueType.INTEGER,
        default_value=0,
        value=None,
    )


def _make_service() -> SettingsService:
    """Build a SettingsService with a mocked session and user."""
    return SettingsService(session=AsyncMock(), user=MagicMock())


class TestBulkUpdate:
    """Tests for bulk_update deterministic lock ordering."""

    @pytest.mark.asyncio
    async def test_applies_updates_in_sorted_key_order_preserving_response_order(self) -> None:
        """Assert deterministic lock order and preserved response order.

        The per-key UPDATE statements must be issued sorted by setting key
        (so concurrent bulk writes cannot deadlock), while the returned list
        keeps the caller's ordering.
        """
        service = _make_service()
        keys = ["zulu.interval", "mike.interval", "alpha.interval"]
        updates = [SettingBulkUpdateItem(key=key, value=10) for key in keys]
        settings_by_key = {key: _make_setting(key) for key in keys}

        async def _fake_get_by_key(key: str) -> RuntimeSetting:
            return settings_by_key[key]

        async def _fake_apply_update(
            *,
            key: str,
            value: object,
            expected_version: int | None = None,
            current: RuntimeSetting | None = None,
        ) -> RuntimeSettingRead:
            return setting_to_read(settings_by_key[key])

        service._get_by_key = AsyncMock(side_effect=_fake_get_by_key)
        service._apply_update = AsyncMock(side_effect=_fake_apply_update)

        with (
            patch("syntara.settings.services.settings_service.AuditEventDispatcher.dispatch") as mock_dispatch,
            patch(
                "syntara.settings.services.settings_service._invalidate_and_publish",
                new_callable=AsyncMock,
            ) as mock_invalidate,
        ):
            results = await service.bulk_update(updates)

        applied_keys = [call.kwargs["key"] for call in service._apply_update.call_args_list]
        assert applied_keys == sorted(keys), "updates must be applied in sorted key order"
        assert [result.key for result in results] == keys, "response must keep the caller's order"
        service.session.commit.assert_awaited_once()

        # Every key still gets its cache invalidation and audit dispatch.
        invalidated_keys = [call.args[0] for call in mock_invalidate.call_args_list]
        assert sorted(invalidated_keys) == sorted(keys)
        assert mock_dispatch.call_count == len(keys) + 1
