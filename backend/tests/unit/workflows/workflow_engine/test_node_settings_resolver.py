"""Tests for node_settings_resolver pure functions."""

from datetime import timedelta

import pytest
from temporalio.exceptions import ApplicationError

from syntara.settings.catalog import SETTINGS_CATALOG
from syntara.workflow_core.graph import ActivityNode
from syntara.workflow_core.models import NodeSettingsFull, RetryPolicyParameters
from syntara.workflow_runtime.engines.temporal.constants import DEFAULT_MAX_OUTPUT_BYTES
from syntara.workflow_runtime.engines.temporal.node_settings_resolver import (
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


def test_resolve_retry_policy_initial_above_default_max_raises() -> None:
    """A node initial interval above the effective cap fails the node.

    Without the cross-check the function builds an activity retry policy whose
    initial wait exceeds its maximum, which the runtime rejects while the
    workflow task retries forever instead of reporting the misconfiguration.
    """
    node = ActivityNode(
        node_id="n1",
        node_type="http_request",
        parameters={},
        settings=NodeSettingsFull(retry_policy=RetryPolicyParameters(initial_interval=61)),
    )
    with pytest.raises(ApplicationError, match="initial_interval"):
        resolve_retry_policy(node, {})


def test_resolve_retry_policy_catalog_initial_above_node_max_raises() -> None:
    """The operator-configured default initial interval is part of the cross-check."""
    node = ActivityNode(
        node_id="n1",
        node_type="http_request",
        parameters={},
        settings=NodeSettingsFull(retry_policy=RetryPolicyParameters(max_interval=5)),
    )
    with pytest.raises(ApplicationError, match="max_interval"):
        resolve_retry_policy(
            node,
            {"workflow_engine.retry_initial_interval": 10, "workflow_engine.retry_max_interval": 60},
        )


def test_resolve_retry_policy_node_initial_above_catalog_max_raises() -> None:
    """A catalog-raised cap still catches a node initial interval above it."""
    node = ActivityNode(
        node_id="n1",
        node_type="http_request",
        parameters={},
        settings=NodeSettingsFull(retry_policy=RetryPolicyParameters(initial_interval=90)),
    )
    with pytest.raises(ApplicationError, match="initial_interval"):
        resolve_retry_policy(node, {"workflow_engine.retry_max_interval": 30})


def test_resolve_retry_policy_initial_within_cap_returns_policy() -> None:
    """A valid interval pair resolves to the same policy shape as before."""
    node = ActivityNode(
        node_id="n1",
        node_type="http_request",
        parameters={},
        settings=NodeSettingsFull(retry_policy=RetryPolicyParameters(initial_interval=10, max_interval=60)),
    )
    policy = resolve_retry_policy(node, {})
    assert policy is not None
    assert policy.initial_interval == timedelta(seconds=10)
    assert policy.maximum_interval == timedelta(seconds=60)
