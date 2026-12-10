"""Tests for node_settings_resolver pure functions."""

import pytest

from syntara.settings.catalog import SETTINGS_CATALOG
from syntara.workflow_core.graph import ActivityNode
from syntara.workflow_core.models import NodeSettingsCof, NodeType
from syntara.workflow_runtime.engines.temporal.constants import DEFAULT_MAX_OUTPUT_BYTES
from syntara.workflow_runtime.engines.temporal.node_settings_resolver import (
    resolve_continue_on_failure,
    resolve_max_output_bytes,
    resolve_retry_policy,
)


def _catalog_defaults() -> dict[str, object]:
    return {e.key: e.default_value for e in SETTINGS_CATALOG if e.key.startswith("workflow_engine.")}


def test_resolve_retry_policy_inline_fallbacks_match_catalog_defaults() -> None:
    """Inline fallbacks in resolve_retry_policy must stay in sync with catalog defaults.

    resolve_retry_policy is called with an empty runtime_settings dict (simulating a
    total cache miss) and again with the full catalog defaults. Both calls must produce
    an identical RetryPolicy, proving the hardcoded fallbacks are exact mirrors of the
    catalog entries. If a catalog default is changed without updating the inline
    fallback (or vice versa), this test fails.
    """
    node = ActivityNode(node_id="n", node_type="script_python", parameters={})

    result_inline = resolve_retry_policy(node, {})
    result_catalog = resolve_retry_policy(node, _catalog_defaults())

    assert result_inline == result_catalog, (
        "Inline fallbacks in resolve_retry_policy diverged from catalog defaults. "
        "Update the hardcoded fallback values in node_settings_resolver.py to match "
        "the default_value entries in settings/catalog.py."
    )


def test_resolve_max_output_bytes_from_catalog() -> None:
    """Catalog value (KB) is converted to bytes."""
    node = ActivityNode(node_id="n", node_type="script_python", parameters={})
    result = resolve_max_output_bytes(node, {"workflow_engine.script_max_output_kb": 512})
    assert result == 512 * 1024


def test_resolve_max_output_bytes_fallback() -> None:
    """Default is used when no catalog value is present."""
    node = ActivityNode(node_id="n", node_type="script_python", parameters={})
    result = resolve_max_output_bytes(node, {})
    assert result == DEFAULT_MAX_OUTPUT_BYTES


def test_resolve_max_output_bytes_non_script_node() -> None:
    """Non-script nodes fall back to default (no catalog key mapped)."""
    node = ActivityNode(node_id="n", node_type="http_request", parameters={})
    result = resolve_max_output_bytes(node, {"workflow_engine.script_max_output_kb": 512})
    assert result == DEFAULT_MAX_OUTPUT_BYTES


_GLOBAL_COF = {"workflow_engine.continue_on_failure": True}


@pytest.mark.parametrize("routing_type", [NodeType.CONDITION, NodeType.SWITCH])
def test_resolve_continue_on_failure_routing_node_ignores_global(routing_type: NodeType) -> None:
    """Routing nodes have no continue_on_failure setting and never inherit the global default.

    A condition/switch failure means no port was chosen; continuing would
    schedule every branch as if all were taken. The catalog default only
    covers nodes that actually support the setting.
    """
    node = ActivityNode(node_id="n", node_type=routing_type.value, parameters={})
    assert resolve_continue_on_failure(node, _GLOBAL_COF) is False


def test_resolve_continue_on_failure_supported_node_inherits_global() -> None:
    """Nodes with a continue_on_failure setting (unset) still inherit the global default."""
    node = ActivityNode(node_id="n", node_type="script_python", parameters={})
    assert resolve_continue_on_failure(node, _GLOBAL_COF) is True


def test_resolve_continue_on_failure_node_setting_overrides_global() -> None:
    """An explicit per-node setting wins over the global default."""
    node = ActivityNode(
        node_id="n",
        node_type="converge",
        parameters={},
        settings=NodeSettingsCof(continue_on_failure=False),
    )
    assert resolve_continue_on_failure(node, _GLOBAL_COF) is False
