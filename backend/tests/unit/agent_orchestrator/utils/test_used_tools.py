"""Unit tests for used_tools aggregation from executed tool-call trace steps."""

from __future__ import annotations

from typing import Any

from syntara.agent_orchestrator.utils.used_tools import aggregate_used_tools


class TestAggregateUsedTools:
    """Tests for aggregate_used_tools counting executed tool_call trace steps."""

    def test_empty_steps(self) -> None:
        assert aggregate_used_tools(None) == []
        assert aggregate_used_tools([]) == []

    def test_counts_executed_tool_call_steps(self) -> None:
        steps: list[Any] = [
            {"type": "reasoning", "content": "thinking"},
            {"type": "tool_call", "tool_name": "search"},
            {"type": "tool_result", "tool_name": "search", "status": "success"},
            {"type": "tool_call", "tool_name": "fetch"},
            {"type": "final_answer", "content": "done"},
        ]
        assert aggregate_used_tools(steps) == [
            {"name": "fetch", "count": 1},
            {"name": "search", "count": 1},
        ]

    def test_counts_repeated_executions_of_one_tool(self) -> None:
        steps = [
            {"type": "tool_call", "tool_name": "search"},
            {"type": "tool_result", "tool_name": "search"},
            {"type": "tool_call", "tool_name": "search"},
            {"type": "tool_result", "tool_name": "search"},
            {"type": "tool_call", "tool_name": "search"},
        ]
        assert aggregate_used_tools(steps) == [{"name": "search", "count": 3}]

    def test_ignores_non_tool_call_steps_and_blank_names(self) -> None:
        steps: list[Any] = [
            {"type": "tool_result", "tool_name": "fetch", "status": "success"},
            {"type": "final_answer", "content": "done"},
            {"type": "tool_call"},
            {"type": "tool_call", "tool_name": ""},
            {"type": "tool_call", "tool_name": None},
            "not-a-dict",
        ]
        assert aggregate_used_tools(steps) == []

    def test_counts_failed_executions(self) -> None:
        """A tool that ran and failed still executed and must be counted."""
        steps = [
            {"type": "tool_call", "tool_name": "search"},
            {"type": "tool_result", "tool_name": "search", "status": "failed"},
        ]
        assert aggregate_used_tools(steps) == [{"name": "search", "count": 1}]
