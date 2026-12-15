"""Helpers for aggregating tool usage from executed tool-call trace steps."""

from __future__ import annotations

from collections import Counter
from typing import Any


def aggregate_used_tools(steps: list[Any] | None) -> list[dict[str, Any]]:
    """Build ``[{name, count}, ...]`` from executed tool_call steps in an agent trace.

    Args:
        steps: Agent trace steps (may be None/empty). Only steps of type
            ``tool_call`` are counted — these are recorded when a tool actually
            starts executing, so requested-but-never-run tool calls (invalid or
            not-selected names) are excluded and repeated executions are counted.

    Returns:
        Sorted list of tool name → execution count entries. Empty when no tool
        executions were recorded.

    """
    if not steps:
        return []

    counts: Counter[str] = Counter()
    for step in steps:
        if not isinstance(step, dict) or step.get("type") != "tool_call":
            continue
        name = step.get("tool_name")
        if isinstance(name, str) and name:
            counts[name] += 1

    return [{"name": name, "count": count} for name, count in sorted(counts.items())]
